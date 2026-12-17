#!/usr/bin/env python3
"""SCUMM v0/v1 C64 sound driver, ported from ScummVM -> per-tick SID writes.

A line-by-line port of ScummVM engines/scumm/players/player_sid.cpp (itself
a reimplementation of the Lucasfilm C64 driver; the $xxxx comments are the
original routine addresses, kept from there).  It plays the C64 Maniac
Mansion / Zak McKracken sound resources -- music and effects alike -- and
records every SID register write per driver tick, so the result can go
through the existing SID pipeline (tools/audio/sid2stream.py's Format-A records,
tools/audio/sid/build_stream_player.py for a listening PSID).

Pointers become offsets: the driver's songPosPtr / chanFileData always equal
resource base + the offset kept beside them, and resources never move here,
so only the offsets are kept.  Everything else (state names, 8/16-bit
wrap-around, the swap/background-sound machinery, the priority logic) is
kept as in the C++ so a divergence is easy to find by reading both.

Sound resources: the bytes as SCUMM loads them (u16 size, 2 bytes, then
data from +4; tools/audio/zak_c64_extract.py writes them as sounds/sNNN.bin).
byte 4 == 7 marks music (ScummVM's auto-detection).

Timing: the driver ticks once per frame of the machine it runs on: 60 Hz
on NTSC (what the music was written for, and ScummVM's choice), 50 Hz on a
PAL C64 (16% slower).  Its frequency table is NTSC too, so on a PAL SID
every note is 3.8% flat.  render() offers both:
  as_composed (default)  60 Hz ticks re-timed onto 50 Hz frames, frequency
                         and pulse writes scaled to PAL pitch
  pal_original           one tick per 50 Hz frame, NTSC values unscaled --
                         what a PAL C64 owner heard

  python3 tools/audio/player_sid.py SOUND_ID [--sounds DIR] [--pal-original]
          [--seconds S] [-o OUT.sidstream] [--psid OUT.sid] [--wav OUT.wav]
          [--dump]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import os
import struct
import subprocess
import sys
import tempfile

HERE = str(TOOLS)
sys.path.insert(0, HERE)

BITMASK = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40]
BITMASK_INV = [0xFE, 0xFD, 0xFB, 0xF7, 0xEF, 0xDF, 0xBF]
SID_REG_OFFSET = [0, 7, 14, 21, 2, 9, 16]

# NTSC frequency table (also used by the PAL releases).
FREQ_TBL = [
    0x0000, 0x010C, 0x011C, 0x012D, 0x013E, 0x0151, 0x0166, 0x017B,
    0x0191, 0x01A9, 0x01C3, 0x01DD, 0x01FA, 0x0218, 0x0238, 0x025A,
    0x027D, 0x02A3, 0x02CC, 0x02F6, 0x0323, 0x0353, 0x0386, 0x03BB,
    0x03F4, 0x0430, 0x0470, 0x04B4, 0x04FB, 0x0547, 0x0598, 0x05ED,
    0x0647, 0x06A7, 0x070C, 0x0777, 0x07E9, 0x0861, 0x08E1, 0x0968,
    0x09F7, 0x0A8F, 0x0B30, 0x0BDA, 0x0C8F, 0x0D4E, 0x0E18, 0x0EEF,
    0x0FD2, 0x10C3, 0x11C3, 0x12D1, 0x13EF, 0x151F, 0x1660, 0x17B5,
    0x191E, 0x1A9C, 0x1C31, 0x1DDF, 0x1FA5, 0x2187, 0x2386, 0x25A2,
    0x27DF, 0x2A3E, 0x2CC1, 0x2F6B, 0x323C, 0x3539, 0x3863, 0x3BBE,
    0x3F4B, 0x430F, 0x470C, 0x4B45, 0x4FBF, 0x547D, 0x5983, 0x5ED6,
    0x6479, 0x6A73, 0x70C7, 0x777C, 0x7E97, 0x861E, 0x8E18, 0x968B,
    0x9F7E, 0xA8FA, 0xB306, 0xBDAC, 0xC8F3, 0xD4E6, 0xE18F, 0xEEF8,
    0xFD2E]

SONG_CHANNEL_OFFSET = [6, 8, 10]
RES_ID_CHANNEL = [3, 4, 5]

CHAN_BUFFER_INIT = [
    [0x00, 0x00, 0x00, 0x00, 0x7f, 0x01, 0x19, 0x00, 0x00, 0x00, 0x2d, 0x00,
     0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xf0, 0x40, 0x10, 0x04, 0x00, 0x00,
     0x00, 0x04, 0x27, 0x03, 0xff, 0xff, 0x01] + [0] * 14,
    [0x00, 0x00, 0x00, 0x00, 0x7f, 0x01, 0x19, 0x00, 0x00, 0x00, 0x2d, 0x00,
     0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xf0, 0x20, 0x10, 0x04, 0x00, 0x00,
     0x00, 0x04, 0x27, 0x03, 0xff, 0xff, 0x02] + [0] * 14,
    [0x00, 0x00, 0x00, 0x00, 0x7f, 0x01, 0x19, 0x00, 0x00, 0x00, 0x2d, 0x00,
     0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xf0, 0x20, 0x10, 0x04, 0x00, 0x00,
     0x00, 0x04, 0x27, 0x03, 0xff, 0xff, 0x02] + [0] * 14,
]

NTSC_CLOCK = 1022727
PAL_CLOCK = 985248


def u16(d, o):
    return d[o] | (d[o + 1] << 8)


class PlayerSID:
    def __init__(self, sounds):
        """sounds: {id: bytes} -- resources as SCUMM loads them."""
        self.sounds = {k: bytearray(v) for k, v in sounds.items()}
        self.writes = []                 # SID writes of the current tick
        self.chanBuffer = [bytearray(b) for b in CHAN_BUFFER_INIT]

        self.resID_song = 0
        self.statusBits1A = 0
        self.statusBits1B = 0
        self.busyChannelBits = 0
        self.SIDReg23 = 0
        self.SIDReg23Stuff = 0
        self.SIDReg24 = 0
        self.bgSoundResID = 0
        self.freeChannelCount = 0
        self.usedChannelBits = 0
        self.var481A = 0
        self.songChannelBits = 0
        self.SIDReg24_HiNibble = 0
        self.chansWithLowerPrioCount = 0
        self.minChanPrio = 0
        self.minChanPrioIndex = 0

        self._music = None               # resource id of the song (or None)
        self.actSongFileData = None      # resource id
        self.songFileOrChanBufData = None

        self.initializing = False
        self._soundInQueue = False
        self.isVoiceChannel = False
        self.isMusicPlaying = False
        self.swapVarLoaded = False
        self.bgSoundActive = False
        self.filterUsed = False
        self.pulseWidthSwapped = False
        self.swapPrepared = False
        self.filterSwapped = False
        self.keepSwapVars = False
        self.actFilterHasLowerPrio = False

        self.chanDataOffset = [0] * 3
        self.freqReg = [0] * 7
        self.vec6 = [0] * 7
        self.songFileOrChanBufOffset = [0] * 7
        self.freqDelta = [0] * 7
        self.freqDeltaCounter = [0] * 7
        self.vec20 = [None] * 7
        self.resStatus = [0] * 70
        self.attackReg = [0] * 3
        self.sustainReg = [0] * 3
        self.phaseBit = [0] * 3
        self.releasePhase = [False] * 3
        self._soundQueue = [-1] * 7
        self.channelMap = [0] * 7
        self.songPosUpdateCounter = [0] * 7
        self.chanPrio = [0] * 7
        self.waveCtrlReg = [0] * 7
        self.stepTbl = [0] * 33

        self.swapAttack = [0] * 3        # [2] in the C++; index 2 never reaches it
        self.swapSustain = [0] * 3
        self.swapSongPrio = [0] * 3
        self.swapVec479C = [0] * 3
        self.swapSongPosUpdateCounter = [0] * 3
        self.swapWaveCtrlReg = [0] * 3
        self.swapFreqReg = [0] * 3
        self.swapVec11 = [0] * 3
        self.swapVec10 = [0] * 3
        self.swapVec20 = [None] * 3
        self.swapVec8 = [0] * 3

        self._music_timer = 0
        # initSID: synchronise the waveform generators
        for r in (4, 11, 18):
            self.SID_Write(r, 0x08)
        for r in (4, 11, 18):
            self.SID_Write(r, 0x00)
        self.resetSID()

    # ---- resources --------------------------------------------------------
    def getResource(self, resID):
        if resID is None or resID == 0:
            return None
        if resID in (3, 4, 5):
            return self.chanBuffer[resID - 3]
        return self.sounds.get(resID)

    def SID_Write(self, reg, data):
        self.writes.append((reg, data & 0xFF))

    # ---- music ------------------------------------------------------------
    def handleMusicBuffer(self):  # $33cd
        channel = 2
        while channel >= 0:
            if (self.statusBits1A & BITMASK[channel]) == 0 or \
                    (self.busyChannelBits & BITMASK[channel]) != 0:
                channel -= 1
                continue
            if self.setupSongFileData() == 1:
                return
            song = self.getResource(self.actSongFileData)
            p = self.chanDataOffset[channel]
            l_freq = 0
            l_keepFreq = False
            y = 0
            curByte = song[p + y]
            y += 1
            if curByte == 0:
                self.func_3674(channel)
                if not self.isMusicPlaying:
                    return
                continue
            elif curByte == 0xFF:
                l_keepFreq = True
            else:
                l_freq = FREQ_TBL[curByte]

            local1 = 0
            curByte = song[p + y]
            y += 1
            isLastCmdByte = (curByte & 0x80) != 0
            curStepSum = self.stepTbl[curByte & 0x7f]
            i = 0
            while not isLastCmdByte and i < 2:
                curByte = song[p + y]
                y += 1
                isLastCmdByte = (curByte & 0x80) != 0
                if curByte & 0x40:
                    self._music_timer = curByte & 0x3f   # zak theme (95) only
                else:
                    local1 = curByte & 0x3f
                i += 1

            self.chanDataOffset[channel] = (self.chanDataOffset[channel] + y) & 0xFFFF
            l_chanBuf = self.getResource(RES_ID_CHANNEL[channel])

            if local1 != 0:
                # Instruments sit 15 bytes apart but 22 are copied: the
                # driver reads into the next one, and past the resource
                # for the last (whatever follows in C64 memory / the
                # ScummVM heap).  Past the end reads as 0 here.
                off = u16(song, local1 * 2 + 12)

                def sb(k):
                    return song[k] if k < len(song) else 0
                for i in range(5):
                    l_chanBuf[15 + i] = sb(off + i)
                self.phaseBit[channel] = sb(off + 4)
                for i in range(17):
                    l_chanBuf[25 + i] = sb(off + 5 + i)

            if l_keepFreq:
                if not self.releasePhase[channel]:
                    l_chanBuf[10] &= 0xfe
                self.releasePhase[channel] = True
            else:
                if self.releasePhase[channel]:
                    l_chanBuf[19] = self.phaseBit[channel]
                    l_chanBuf[10] |= 0x01
                l_chanBuf[11] = l_freq & 0xFF
                l_chanBuf[12] = (l_freq >> 8) & 0xFF
                self.releasePhase[channel] = False

            l_chanBuf[13] = curStepSum & 0xFF
            l_chanBuf[14] = (curStepSum >> 8) & 0xFF

            self._soundQueue[channel] = RES_ID_CHANNEL[channel]
            self.processSongData(channel)
            self._soundQueue[channel + 4] = RES_ID_CHANNEL[channel]
            self.processSongData(channel + 4)
            channel -= 1

    def setupSongFileData(self):  # $36cb
        if self._music is None:
            for i in range(2, -1, -1):
                if self.songChannelBits & BITMASK[i]:
                    self.func_3674(i)
            return 1
        self.songFileOrChanBufData = self._music
        if self._music == self.actSongFileData:
            return 0
        self.actSongFileData = self._music
        return -1

    def func_3674(self, channel):  # $3674
        self.statusBits1B &= BITMASK_INV[channel]
        if self.statusBits1B == 0:
            self.isMusicPlaying = False
            self.safeUnlockResource(self.resID_song)
            for i in range(3):
                self.safeUnlockResource(RES_ID_CHANNEL[i])
        self.chanPrio[channel] = 2
        self.statusBits1A &= BITMASK_INV[channel]
        self.phaseBit[channel] = 0
        self.func_4F45(channel)

    def resetPlayerState(self):  # $48f7
        for i in range(6, -1, -1):
            self.releaseChannel(i)
        self.isMusicPlaying = False
        self.statusBits1B = 0
        self.statusBits1A = 0
        self.freeChannelCount = 3
        self.swapPrepared = False
        self.filterSwapped = False
        self.pulseWidthSwapped = False

    def resetSID(self):  # $48D8
        self.SIDReg24 = 0x0f
        for r in (4, 11, 18, 23, 21, 22):
            self.SID_Write(r, 0)
        self.SID_Write(24, self.SIDReg24)
        self.resetPlayerState()

    def onTimer(self):  # $481B
        if self.initializing:
            return
        if self._soundInQueue:
            for i in range(6, -1, -1):
                if self._soundQueue[i] != -1:
                    self.processSongData(i)
            self._soundInQueue = False
        if self.busyChannelBits == 0:
            return
        for i in range(6, -1, -1):
            if self.busyChannelBits & BITMASK[i]:
                self.updateFreq(i)
        if self.swapPrepared:
            self.swapVars(0, 0)
            self.swapVarLoaded = True
            self.updateFreq(0)
            self.swapVars(0, 0)
            if self.pulseWidthSwapped:
                self.swapVars(4, 1)
                self.updateFreq(4)
                self.swapVars(4, 1)
            self.swapVarLoaded = False
        for i in range(6, -1, -1):
            if self.busyChannelBits & BITMASK[i]:
                self.setSIDWaveCtrlReg(i)
        if self.isMusicPlaying:
            self.handleMusicBuffer()

    # ---- song data --------------------------------------------------------
    def processSongData(self, channel):  # $4939
        self.channelMap[channel] = self._soundQueue[channel]
        self._soundQueue[channel] = -1
        self.songPosUpdateCounter[channel] = 0
        self.isVoiceChannel = channel < 3
        self.songFileOrChanBufOffset[channel] = self.vec6[channel]
        self.setupSongPtr(channel)
        if self.songFileOrChanBufData is None:
            self.releaseResourceUnk(channel)
            return
        self.vec20[channel] = self.songFileOrChanBufData
        data = self.getResource(self.songFileOrChanBufData)
        base = self.songFileOrChanBufOffset[channel]
        y = -1
        if channel < 4:
            y += 1
            if channel == 3:
                y = self.readSetSIDFilterAndProps(y, data, base)
            elif self.statusBits1A & BITMASK[channel]:
                y += 1
            else:
                self.waveCtrlReg[channel] = data[base + y]
                y += 1
                if data[base + y] & 0x0f:
                    self.SIDReg23 |= BITMASK[channel]
                else:
                    self.SIDReg23 &= BITMASK_INV[channel]
                self.SID_Write(23, self.SIDReg23)
        self.saveSongPos(y, channel)
        self.busyChannelBits |= BITMASK[channel]
        self.readSongChunk(channel)

    def readSetSIDFilterAndProps(self, y, data, base):  # $49e7
        self.SIDReg23 |= data[base + y]
        self.SID_Write(23, self.SIDReg23)
        y += 1
        self.SIDReg24 = data[base + y]
        self.SID_Write(24, self.SIDReg24)
        return y

    def saveSongPos(self, y, channel):
        y += 1
        self.songFileOrChanBufOffset[channel] = (self.songFileOrChanBufOffset[channel] + y) & 0xFFFF

    def updateFreq(self, channel):
        self.isVoiceChannel = channel < 3
        self.freqDeltaCounter[channel] -= 1
        if self.freqDeltaCounter[channel] < 0:
            self.readSongChunk(channel)
        else:
            self.freqReg[channel] = (self.freqReg[channel] + self.freqDelta[channel]) & 0xFFFF
        self.setSIDFreqAS(channel)

    def resetFreqDelta(self, channel):
        self.freqDeltaCounter[channel] = 0
        self.freqDelta[channel] = 0

    def readSongChunk(self, channel):  # $4a6b
        while True:
            if self.setupSongPtr(channel) == 1:
                self.releaseResourceUnk(1)
                return
            data = self.getResource(self.songFileOrChanBufData)
            p = self.songFileOrChanBufOffset[channel]

            def b(k):
                return data[p + k]

            cmd = b(0)
            if cmd == 0:
                self.songPosUpdateCounter[channel] = 0
                self.var481A = -1
                self.releaseChannel(channel)
                return
            if self.isVoiceChannel:
                if cmd & 0x01:
                    self.waveCtrlReg[channel] |= 0x01
                else:
                    self.waveCtrlReg[channel] &= 0xfe
            if cmd & 0x02:
                self.var481A = -1
                self.releaseChannel(channel)
                return
            y = 0
            if cmd & 0x04:
                y += 2
                self.freqReg[channel] = u16(data, p + y - 1)
                if not (cmd & 0x40):
                    y += 2
                    self.freqDeltaCounter[channel] = u16(data, p + y - 1)
                    y += 2
                    self.freqDelta[channel] = u16(data, p + y - 1)
                else:
                    self.resetFreqDelta(channel)
            else:
                self.resetFreqDelta(channel)
            if self.isVoiceChannel and (cmd & 0x08):
                self.waveCtrlReg[channel] &= 0xfe
                self.setSIDWaveCtrlReg(channel)
                y += 1
                self.attackReg[channel] = b(y)
                y += 1
                self.sustainReg[channel] = b(y)
                self.waveCtrlReg[channel] |= (cmd & 0x01)
            if cmd & 0x10:
                y += 1
                cur = b(y)
                if self.isVoiceChannel and (cur & 0x01):
                    reg = SID_REG_OFFSET[channel + 4]
                    y += 2
                    self.SID_Write(reg, b(y - 1))
                    self.SID_Write(reg + 1, b(y))
                if cur & 0x02:
                    y += 1
                    y = self.readSetSIDFilterAndProps(y, data, p)
                    y += 2
                    self.SID_Write(21, b(y - 1))
                    self.SID_Write(22, b(y))
                if cur & 0x04:
                    self.resetFreqDelta(channel)
                    y += 2
                    self.freqDeltaCounter[channel] = u16(data, p + y - 1)
            if cmd & 0x20:
                y += 1
                self.waveCtrlReg[channel] = (self.waveCtrlReg[channel] & 0x0f) | b(y)
            if cmd & 0x80:
                if self.songPosUpdateCounter[channel] == 1:
                    y += 2
                    self.songPosUpdateCounter[channel] -= 1
                    self.saveSongPos(y, channel)
                else:
                    y += 1
                    self.songFileOrChanBufOffset[channel] = (self.songFileOrChanBufOffset[channel] - b(y)) & 0xFFFF
                    y += 1
                    if self.songPosUpdateCounter[channel] == 0:
                        self.songPosUpdateCounter[channel] = b(y)
                    else:
                        self.songPosUpdateCounter[channel] = (self.songPosUpdateCounter[channel] - 1) & 0xFF
            else:
                self.saveSongPos(y, channel)
                return

    def setSIDFreqAS(self, channel):  # $4be6
        if self.swapVarLoaded:
            return
        reg = SID_REG_OFFSET[channel]
        self.SID_Write(reg, self.freqReg[channel] & 0xFF)
        self.SID_Write(reg + 1, (self.freqReg[channel] >> 8) & 0xFF)
        if channel < 3:
            self.SID_Write(reg + 5, self.attackReg[channel])
            self.SID_Write(reg + 6, self.sustainReg[channel])

    def setSIDWaveCtrlReg(self, channel):  # $4C0D
        if channel < 3:
            self.SID_Write(SID_REG_OFFSET[channel] + 4, self.waveCtrlReg[channel])

    def setupSongPtr(self, channel):  # $4C1C
        resID = self.channelMap[channel]
        if self.getResource(resID) is None:
            self.releaseResourceUnk(resID)
            if resID == self.bgSoundResID:
                self.bgSoundResID = 0
                self.bgSoundActive = False
                self.swapPrepared = False
                self.pulseWidthSwapped = False
            return 1
        self.songFileOrChanBufData = resID
        if resID == self.vec20[channel]:
            return 0
        self.vec20[channel] = resID
        return -1

    # ---- resource locks (no audible effect, kept for fidelity) ------------
    def unlockResource(self, idx):  # $4CDA
        if 0 <= idx < 70 and (self.resStatus[idx] & 0x7F) != 0:
            self.resStatus[idx] -= 1

    def lockResource(self, idx):  # $4ff4
        if not self.isMusicPlaying and 0 <= idx < 70:
            self.resStatus[idx] = (self.resStatus[idx] + 1) & 0xFF

    def safeUnlockResource(self, idx):  # $4FEA
        if not self.isMusicPlaying:
            self.unlockResource(idx)

    # ---- channels ---------------------------------------------------------
    def countFreeChannels(self):  # $4f26
        self.freeChannelCount = sum(1 for i in range(3) if not (self.usedChannelBits & (1 << i)))

    def func_4F45(self, channel):  # $4F45
        if self.swapVarLoaded:
            if channel == 0:
                self.swapPrepared = False
                self.resetSwapVars()
            self.pulseWidthSwapped = False
        else:
            if channel == 3:
                self.filterUsed = False
            if self.chanPrio[channel] == 1:
                if self.var481A == 1:
                    self.prepareSwapVars(channel)
                elif channel < 3:
                    self.clearSIDWaveform(channel)
            elif channel < 3 and self.bgSoundActive and self.swapPrepared and \
                    not (self.filterSwapped and self.filterUsed):
                self.busyChannelBits |= BITMASK[channel]
                self.useSwapVars(channel)
                self.waveCtrlReg[channel] |= 0x01
                self.setSIDWaveCtrlReg(channel)
                self.safeUnlockResource(self.channelMap[channel])
                return
            self.chanPrio[channel] = 0
            self.usedChannelBits &= BITMASK_INV[channel]
            self.countFreeChannels()
        resIndex = self.channelMap[channel]
        self.channelMap[channel] = 0
        self.safeUnlockResource(resIndex)

    def releaseResource(self, resIndex):  # $5031
        self.releaseResChannels(resIndex)
        if resIndex == self.bgSoundResID and self.var481A == -1:
            self.safeUnlockResource(resIndex)
            self.bgSoundResID = 0
            self.bgSoundActive = False
            self.swapPrepared = False
            self.pulseWidthSwapped = False
            self.resetSwapVars()

    def releaseResChannels(self, resIndex):  # $5070
        for i in range(3, -1, -1):
            if resIndex == self.channelMap[i]:
                self.releaseChannel(i)

    def stopSound_intern(self, soundResID):  # $5093
        for i in range(7):
            if soundResID == self._soundQueue[i]:
                self._soundQueue[i] = -1
        self.var481A = -1
        self.releaseResource(soundResID)

    def stopMusic_intern(self):  # $4CAA
        self.statusBits1B = 0
        self.isMusicPlaying = False
        if self.resID_song != 0:
            self.unlockResource(self.resID_song)
        self.chanPrio[0] = self.chanPrio[1] = self.chanPrio[2] = 2
        self.statusBits1A = 0
        self.phaseBit = [0, 0, 0]

    def releaseResourceUnk(self, resIndex):  # $50A4
        self.var481A = -1
        self.releaseResource(resIndex)

    def releaseChannel(self, channel):
        self.stopChannel(channel)
        if channel >= 4:
            return
        if channel < 3:
            self.SIDReg23Stuff = self.SIDReg23
            self.clearSIDWaveform(channel)
        self.func_4F45(channel)
        if channel >= 3:
            return
        if self.SIDReg23 != self.SIDReg23Stuff and (self.SIDReg23 & 0x07) == 0:
            if self.filterUsed:
                self.func_4F45(3)
                self.stopChannel(3)
        self.stopChannel(channel + 4)

    def clearSIDWaveform(self, channel):
        if not self.isMusicPlaying and self.var481A == -1:
            self.waveCtrlReg[channel] &= 0x0e
            self.setSIDWaveCtrlReg(channel)

    def stopChannel(self, channel):
        self.songPosUpdateCounter[channel] = 0
        self.busyChannelBits &= BITMASK_INV[channel]
        if channel >= 4:
            self.channelMap[channel] = 0

    # ---- background-sound swap --------------------------------------------
    def swapVars(self, channel, k):  # $51a5
        def sw(a, b):
            a[channel], b[k] = b[k], a[channel]
        if channel < 3:
            sw(self.attackReg, self.swapAttack)
            sw(self.sustainReg, self.swapSustain)
        sw(self.chanPrio, self.swapSongPrio)
        sw(self.channelMap, self.swapVec479C)
        sw(self.songPosUpdateCounter, self.swapSongPosUpdateCounter)
        sw(self.waveCtrlReg, self.swapWaveCtrlReg)
        sw(self.freqReg, self.swapFreqReg)
        sw(self.freqDeltaCounter, self.swapVec11)
        sw(self.freqDelta, self.swapVec10)
        sw(self.vec20, self.swapVec20)
        sw(self.songFileOrChanBufOffset, self.swapVec8)   # also swaps songPosPtr

    def resetSwapVars(self):  # $52d0
        for i in range(2):
            self.swapAttack[i] = 0
            self.swapSustain[i] = 0
        for i in range(3):
            self.swapSongPrio[i] = 0
            self.swapVec479C[i] = 0
            self.swapSongPosUpdateCounter[i] = 0
            self.swapWaveCtrlReg[i] = 0
            self.swapFreqReg[i] = 0
            self.swapVec11[i] = 0
            self.swapVec10[i] = 0
            self.swapVec20[i] = None
            self.swapVec8[i] = 0

    def prepareSwapVars(self, channel):  # $52E5
        if channel >= 4:
            return
        if channel < 3:
            if not self.keepSwapVars:
                self.resetSwapVars()
            self.swapVars(channel, 0)
            if self.busyChannelBits & BITMASK[channel + 4]:
                self.swapVars(channel + 4, 1)
                self.pulseWidthSwapped = True
        elif channel == 3:
            self.SIDReg24_HiNibble = self.SIDReg24 & 0x70
            self.resetSwapVars()
            self.keepSwapVars = True
            self.swapVars(3, 2)
            self.filterSwapped = True
        self.swapPrepared = True

    def useSwapVars(self, channel):  # $5342
        if channel >= 3:
            return
        self.swapVars(channel, 0)
        self.setSIDFreqAS(channel)
        if self.pulseWidthSwapped:
            self.swapVars(channel + 4, 1)
            self.setSIDFreqAS(channel + 4)
        if self.filterSwapped:
            self.swapVars(3, 2)
            self.SIDReg23 = (self.SIDReg23Stuff & 0xf0) | BITMASK[channel]
            self.SID_Write(23, self.SIDReg23)
            self.SIDReg24 = (self.SIDReg24 & 0x0f) | self.SIDReg24_HiNibble
            self.SID_Write(24, self.SIDReg24)
            self.SID_Write(21, self.freqReg[3] & 0xFF)
            self.SID_Write(22, (self.freqReg[3] >> 8) & 0xFF)
        else:
            self.SIDReg23 = self.SIDReg23Stuff & BITMASK_INV[channel]
            self.SID_Write(23, self.SIDReg23)
        self.swapPrepared = False
        self.pulseWidthSwapped = False
        self.keepSwapVars = False
        self.SIDReg24_HiNibble = 0
        self.filterSwapped = False

    # ---- starting sounds --------------------------------------------------
    def reserveChannel(self, channel, prioValue, chanResIndex):  # $4ffe
        if channel == 3:
            self.filterUsed = True
        elif channel < 3:
            self.usedChannelBits |= BITMASK[channel]
            self.countFreeChannels()
        self.chanPrio[channel] = prioValue
        self.lockResource(chanResIndex)

    def initMusic(self, songResIndex):  # $7de6
        self.unlockResource(self.resID_song)
        self.resID_song = songResIndex
        song = self.getResource(songResIndex)
        if song is None:
            self._music = None
            return
        self._music = songResIndex
        self.actSongFileData = songResIndex
        self.initializing = True
        self._soundInQueue = False
        self.isMusicPlaying = False
        self.resetPlayerState()
        self.lockResource(songResIndex)
        self.buildStepTbl(song[5])
        self.songChannelBits = song[4]
        for i in range(2, -1, -1):
            if self.songChannelBits & BITMASK[i]:
                self.func_7eae(i, song)
        self.isMusicPlaying = True
        self.SIDReg23 &= 0xf0
        self.SID_Write(23, self.SIDReg23)
        self.handleMusicBuffer()
        self.initializing = False
        self._soundInQueue = True

    def func_7eae(self, channel, song):
        self.chanDataOffset[channel] = u16(song, SONG_CHANNEL_OFFSET[channel])
        self.vec6[channel + 4] = 0x0019
        self.vec6[channel] = 0x0008
        self.reserveChannel(channel, 127, RES_ID_CHANNEL[channel])   # func_819b
        self.statusBits1B |= BITMASK[channel]
        self.statusBits1A |= BITMASK[channel]
        self.waveCtrlReg[channel] = 0

    def buildStepTbl(self, step):  # $82B4
        self.stepTbl[0] = 0
        self.stepTbl[1] = (step - 2) & 0xFFFF
        for i in range(2, 33):
            self.stepTbl[i] = (self.stepTbl[i - 1] + step) & 0xFFFF

    def reserveSoundFilter(self, value, chanResIndex):  # $4ED0
        self.reserveChannel(3, value, chanResIndex)
        return 3

    def reserveSoundVoice(self, value, chanResIndex):  # $4EB8
        for i in range(2, -1, -1):
            if (self.usedChannelBits & BITMASK[i]) == 0:
                self.reserveChannel(i, value, chanResIndex)
                return i
        return 0

    def findLessPrioChannels(self, soundPrio):  # $4ED8
        self.minChanPrio = 127
        self.chansWithLowerPrioCount = 0
        for i in range(2, -1, -1):
            if self.usedChannelBits & BITMASK[i]:
                if self.chanPrio[i] < soundPrio:
                    self.chansWithLowerPrioCount += 1
                if self.chanPrio[i] < self.minChanPrio:
                    self.minChanPrio = self.chanPrio[i]
                    self.minChanPrioIndex = i
        if self.chansWithLowerPrioCount == 0:
            return
        self.actFilterHasLowerPrio = soundPrio >= self.chanPrio[3]

    def releaseResourceBySound(self, resID):  # $5088
        self.var481A = 1
        self.releaseResource(resID)

    def readVec6Data(self, x, y, song, chanResID):  # $4E99
        self.vec6[x] = song[y]
        self._soundQueue[x] = chanResID
        return y + 2

    def initSound(self, soundResID):  # $4D0A
        self.initializing = True
        if self.isMusicPlaying and (self.statusBits1A & 0x07) == 0x07:
            self.initializing = False
            return -2
        song = self.getResource(soundResID)
        if song is None:
            self.initializing = False
            return 1
        soundPrio = song[4]
        if soundPrio == 1:
            self.bgSoundResID = soundResID
            self.bgSoundActive = True
        requested = 0
        if (song[5] & 0x40) == 0:
            requested += 1
            if song[5] & 0x02:
                requested += 1
            if song[5] & 0x08:
                requested += 1
        filterNeeded = (song[5] & 0x20) != 0
        filterBlocked = self.filterUsed and filterNeeded
        if filterBlocked or self.freeChannelCount < requested:
            self.findLessPrioChannels(soundPrio)
            if (self.freeChannelCount + self.chansWithLowerPrioCount < requested) or \
                    (filterBlocked and not self.actFilterHasLowerPrio):
                self.initializing = False
                return -1
            if filterBlocked:
                if soundPrio < self.chanPrio[3]:
                    self.initializing = False
                    return -1
                self.releaseResourceBySound(self.channelMap[3])
            while self.freeChannelCount < requested or (filterNeeded and self.filterUsed):
                self.findLessPrioChannels(soundPrio)
                if self.minChanPrio >= soundPrio:
                    self.initializing = False
                    return -1
                self.releaseResourceBySound(self.channelMap[self.minChanPrioIndex])
        b5 = song[5]
        if b5 & 0x40:
            x = self.reserveSoundFilter(soundPrio, soundResID)
        else:
            x = self.reserveSoundVoice(soundPrio, soundResID)
        first = x
        y = 6
        if b5 & 0x01:
            x += 4
            y = self.readVec6Data(x, y, song, soundResID)
        if b5 & 0x02:
            x = self.reserveSoundVoice(soundPrio, soundResID)
            y = self.readVec6Data(x, y, song, soundResID)
        if b5 & 0x04:
            x += 4
            y = self.readVec6Data(x, y, song, soundResID)
        if b5 & 0x08:
            x = self.reserveSoundVoice(soundPrio, soundResID)
            y = self.readVec6Data(x, y, song, soundResID)
        if b5 & 0x10:
            x += 4
            y = self.readVec6Data(x, y, song, soundResID)
        if b5 & 0x20:
            x = self.reserveSoundFilter(soundPrio, soundResID)
            y = self.readVec6Data(x, y, song, soundResID)
        self.vec6[first] = y
        self._soundQueue[first] = soundResID
        self.initializing = False
        self._soundInQueue = True
        return soundResID

    # ---- engine-facing API ------------------------------------------------
    def isMusic(self, nr):
        d = self.getResource(nr)
        return d is not None and d[4] == 0x07

    def startSound(self, nr):
        if self.getResource(nr) is None:
            raise KeyError('sound %d not loaded' % nr)
        if self.isMusic(nr):
            self.initMusic(nr)
        else:
            self.stopSound_intern(nr)
            self.initSound(nr)

    def stopSound(self, nr):
        if nr != -1:
            self.stopSound_intern(nr)

    def stopAllSounds(self):
        self.resetPlayerState()

    def getSoundStatus(self, nr):
        if self.resID_song == nr and self.isMusicPlaying:
            return 1
        for i in range(4):
            if nr == self._soundQueue[i] or nr == self.channelMap[i]:
                return 1
        return 0

    def tick(self):
        """One driver tick -> the SID writes it made (in order)."""
        self.writes = []
        self.onTimer()
        return self.writes


# ---- rendering ---------------------------------------------------------------

def load_sounds(d):
    out = {}
    for f in os.listdir(d):
        if f.startswith('s') and f.endswith('.bin'):
            out[int(f[1:-4])] = open(os.path.join(d, f), 'rb').read()
    return out


def scale_pitch(ticks):
    """NTSC driver values -> PAL pitch: rescale every voice frequency the
    tick leaves written (the 16-bit value both bytes make)."""
    k = NTSC_CLOCK / PAL_CLOCK
    shadow = [0] * 25
    out = []
    for writes in ticks:
        touched = set()
        for reg, val in writes:
            shadow[reg] = val
            if reg in (0, 1, 7, 8, 14, 15):
                touched.add(reg - reg % 7)
        res = [(r, v) for r, v in writes if r not in (0, 1, 7, 8, 14, 15)]
        for base in sorted(touched):
            f = min(0xFFFF, int(round((shadow[base] | shadow[base + 1] << 8) * k)))
            res += [(base, f & 0xFF), (base + 1, f >> 8)]
        out.append(res)
    return out


def retime(ticks, tick_hz, frame_hz=50.0):
    """Tick write lists -> frame write lists (several ticks may share a frame)."""
    n = int(len(ticks) * frame_hz / tick_hz) + 1
    frames = [[] for _ in range(n)]
    for i, w in enumerate(ticks):
        frames[min(n - 1, int(i * frame_hz / tick_hz))].extend(w)
    return frames


def render(sounds, nr, seconds=60.0, pal_original=False, tail_ticks=10):
    """-> (frames of SID writes at 50 Hz, info dict)."""
    p = PlayerSID(sounds)
    init = list(p.writes)
    p.writes = []
    p.startSound(nr)
    first = init + p.writes
    tick_hz = 50.0 if pal_original else 60.0
    ticks = [first]
    limit = int(seconds * tick_hz)
    idle = 0
    ended = None
    for t in range(limit):
        ticks.append(p.tick())
        if not p.getSoundStatus(nr) and p.busyChannelBits == 0:
            idle += 1
            if ended is None:
                ended = t
            if idle >= tail_ticks:
                break
        else:
            idle = 0
            ended = None
    if not pal_original:
        ticks = scale_pitch(ticks)
        frames = retime(ticks, tick_hz)
    else:
        frames = ticks
    info = {'sound': nr, 'music': p.isMusic(nr), 'ticks': len(ticks),
            'tick_hz': tick_hz, 'frames': len(frames),
            'ended': ended is not None, 'seconds': round(len(frames) / 50.0, 2)}
    return frames, info


def main():
    from game_paths import GamePaths
    import sid2stream as s2s
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('sound', type=int)
    ap.add_argument('--sounds', help='dir of sNNN.bin (default zak-towns unpacked/c64/sounds)')
    ap.add_argument('--seconds', type=float, default=60.0, help='cap for looping sounds')
    ap.add_argument('--pal-original', action='store_true')
    ap.add_argument('-o', '--out', help='write a .sidstream')
    ap.add_argument('--psid', help='write a listening PSID')
    ap.add_argument('--wav', help='render a WAV with sidplayfp (implies a PSID)')
    ap.add_argument('--dump', action='store_true', help='print the per-frame writes')
    args = ap.parse_args()
    sd = args.sounds or str(GamePaths('zak-towns').unpacked / 'c64' / 'sounds')
    frames, info = render(load_sounds(sd), args.sound, args.seconds, args.pal_original)
    if args.dump:
        for i, w in enumerate(frames):
            if w:
                print('%5d %s' % (i, ' '.join('%02x=%02x' % rv for rv in w)))
    dd, entry, spill = s2s.dedup_frames(frames)
    body, _ = s2s.serialize(dd, entry, None)
    info.update(body_bytes=len(body), **spill)
    print(' '.join('%s=%s' % kv for kv in info.items()))
    tmp = tempfile.mkdtemp(prefix='player_sid_')
    stream = args.out or os.path.join(tmp, 's%03d.sidstream' % args.sound)
    s2s.write_sidstream(stream, body, False, 0.0, 2, 0)
    if args.psid or args.wav:
        psid = args.psid or os.path.join(tmp, 's%03d.sid' % args.sound)
        subprocess.run([sys.executable, os.path.join(HERE, 'audio/sid', 'build_stream_player.py'),
                        stream, '-o', psid, '--build', os.path.join(tmp, 'build')], check=True)
        if args.wav:
            secs = int(info['seconds']) + 2
            subprocess.run(['sidplayfp', '-q', '-vp', '-t%d' % secs, '-w' + args.wav, psid],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
