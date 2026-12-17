"""iMUSE sequencer, ported from ScummVM for v5 SCUMM AdLib music (MI2, FOA).

Mirrors (with the MI2 settings: _newSystem false, _dynamicChanAllocation
false, no percussion for 'ADL ', music volume at maximum):
  engines/scumm/imuse/imuse.cpp        IMuseInternal: parts pool, channel
                                       allocation, global instruments,
                                       startSound/stopSound, sequencer_timers
  engines/scumm/imuse/imuse_player.cpp Player: start parameters, send(),
                                       sysEx(), hooks (maybe_*), jump, loop
  engines/scumm/imuse/imuse_part.cpp   Part
  engines/scumm/imuse/sysex_scumm.cpp  sysexHandler_Scumm
  audio/midiparser.cpp                 MidiParser: onTimer, jumpToTick
                                       (smart jump), hanging notes, setTrack
  audio/midiparser_smf.cpp             (velocity-0 note-on -> note-off; one
                                       subtrack per track in format 2)

Script interface (step 4): IMuse.do_command mirrors doCommand_internal for
the pre-Sam&Max games (MI2, FOA); IMuse.sound_kludge / process_sound_queue
mirror Sound::soundKludge / processSoundQueues (the result of each queued
command lands in IMuse.sound_result, i.e. VAR_SOUNDRESULT).  The Sam & Max
only paths (ImSetTrigger, deferred commands, the newer speed/volume
semantics) are not ported.  ScummVM's MI2 workarounds in startSound_internal
and doCommand(1/6) are kept, behind IMuse.game == "monkey2".
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
from . import smf
from .adlib_driver import AdLibDriver, BASE_TEMPO_US, OPL_CALLBACK_HZ, s8

TICKS_PER_BEAT = 480
TRIGGER_ID, COMMAND_ID = 0, 1


def _s16(v):
    v &= 0xFFFF
    return v - 65536 if v & 0x8000 else v


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def transpose_clamp(a, b, c):
    if b > a:
        a += (b - a + 11) // 12 * 12
    if c < a:
        a -= (a - c + 11) // 12 * 12
    return a


def be16(b, o):
    return (b[o] << 8) | b[o + 1]


# --- MidiParser -------------------------------------------------------------

class Parser:
    """MidiParser + MidiParser_SMF for one Player.  `idx` is the index of
    _nextEvent in the active track; times are microseconds."""

    def __init__(self, player, song):
        self.drv = player
        self.tracks = song.tracks
        self.ppqn = song.division
        self.smart_jump = True               # Player sets mpSmartJump = 1
        self.timer_rate = BASE_TEMPO_US
        self.active_track = 0
        self.idx = 0
        self.tracking = False
        self.reset_tracking()
        self.active_notes = [0] * 128
        self.hanging = [[0, 0, 0] for _ in range(32)]   # channel, note, timeLeft
        self.hanging_count = 0
        self.abort = False
        self.jumping = False
        self.set_tempo(500000)
        self.set_track(0)

    # Tracker
    def reset_tracking(self):
        self.idx = 0
        self.tracking = False
        self.play_time = self.play_tick = 0
        self.last_event_time = self.last_event_tick = 0

    def _save(self):
        return (self.idx, self.tracking, self.play_time, self.play_tick,
                self.last_event_time, self.last_event_tick)

    def _restore(self, s):
        (self.idx, self.tracking, self.play_time, self.play_tick,
         self.last_event_time, self.last_event_tick) = s

    @property
    def events(self):
        return self.tracks[self.active_track]

    def set_tempo(self, tempo):
        self.tempo = tempo
        self.psec = (tempo + (self.ppqn >> 2)) // self.ppqn

    def send(self, status, p1=0, p2=0):
        if self.drv is not None:
            self.drv.send(status, p1, p2)

    def active_note(self, chan, note, active):
        if note >= 128 or chan >= 16:
            return
        if active:
            self.active_notes[note] |= 1 << chan
        else:
            self.active_notes[note] &= ~(1 << chan)
        for h in self.hanging:
            if h[0] == chan and h[1] == note and h[2]:
                h[2] = 0
                self.hanging_count -= 1
                break

    def hanging_note(self, chan, note, time_left, recycle=True):
        if self.hanging_count >= len(self.hanging):
            return
        best = None
        for h in self.hanging:
            if h[0] == chan and h[1] == note:
                if h[2] and h[2] < time_left and recycle:
                    return
                best = h
                if h[2]:
                    if recycle:
                        self.send(0x80 | chan, note, 0)
                    self.hanging_count -= 1
                break
            elif best is None and h[2] == 0:
                best = h
        if time_left <= 0:
            time_left = 1
        if best is not None:
            best[0], best[1], best[2] = chan, note, time_left
            self.hanging_count += 1

    def all_notes_off(self):
        if self.drv is None:
            return
        for n in range(128):
            for c in range(16):
                if self.active_notes[n] & (1 << c):
                    self.send(0x80 | c, n, 0)
        for h in self.hanging:
            if h[2]:
                self.send(0x80 | h[0], h[1], 0)
                h[2] = 0
        self.hanging_count = 0
        for c in range(16):                       # MidiDriver_BASE::stopAllNotes
            self.send(0xB0 | c, 0x7B, 0)
        self.active_notes = [0] * 128

    def stop_playing(self):
        if self.tracking:
            self.all_notes_off()
        self.reset_tracking()

    def set_track(self, track):
        if track < 0 or track >= len(self.tracks):
            return False
        if track == self.active_track and self.tracking:
            return True
        if self.smart_jump:
            self.hang_all_active_notes()
        elif self.tracking:
            self.all_notes_off()
        self.reset_tracking()
        self.active_notes = [0] * 128
        self.active_track = track
        self.tracking = True
        return True

    def hang_all_active_notes(self):
        temp = list(self.active_notes)
        ev = self.events
        base_tick = self.last_event_tick
        k = self.idx
        while any(temp):
            k += 1                      # parseNextEvent: past the current event
            if k >= len(ev) or (ev[k].status == 0xFF and ev[k].data.get("type") == 0x2F):
                for n in range(128):
                    for c in range(16):
                        if temp[n] & (1 << c):
                            self.active_note(c, n, False)
                            self.send(0x80 | c, n, 0)
                break
            e = ev[k]
            if e.status & 0xF0 == 0x80:
                n, c = e.raw[0], e.status & 0x0F
                if temp[n] & (1 << c):
                    self.hanging_note(c, n, (e.tick - base_tick) * self.psec, False)
                    temp[n] &= ~(1 << c)

    def jump_to_tick(self, tick, fire=False, stop_notes=True):
        if self.active_track >= len(self.tracks):
            return False
        cur = self._save()
        self.reset_tracking()
        self.tracking = True
        ev = self.events
        if tick > 0:
            while True:
                if self.idx >= len(ev):
                    self._restore(cur)
                    return False
                e = ev[self.idx]
                if e.tick >= tick:
                    self.play_time += (tick - self.last_event_tick) * self.psec
                    self.play_tick = tick
                    break
                if e.status == 0xFF and e.data.get("type") == 0x2F:
                    self._restore(cur)
                    return False
                self.process_event(e, fire)
                t = self.last_event_time + (e.tick - self.last_event_tick) * self.psec
                self.play_time = self.last_event_time = t
                self.play_tick = self.last_event_tick = e.tick
                self.idx += 1
        if stop_notes:
            if not self.smart_jump or not cur[1]:
                self.all_notes_off()
            else:
                target = self._save()
                self._restore(cur)
                self.hang_all_active_notes()
                self._restore(target)
        self.abort = True
        return True

    def process_event(self, e, fire=True):
        st = e.status
        if st == 0xF0:
            if fire and self.drv is not None:
                self.drv.sysex(e.raw[:-1] if e.raw.endswith(b"\xF7") else e.raw)
        elif st == 0xFF:
            t = e.data.get("type")
            if t == 0x2F:
                self.tracking = False
                self.stop_playing()
                if fire and self.drv is not None:
                    self.drv.meta(0x2F)
                return False
            if t == 0x51 and len(e.raw) >= 3:
                self.set_tempo(int.from_bytes(e.raw[:3], "big"))
        elif st == 0xF7:
            pass
        elif fire:
            self.send(st, e.raw[0], e.raw[1])
        return True

    def on_timer(self):
        if not self.tracking or self.drv is None:
            return
        self.abort = False
        end = self.play_time + self.timer_rate
        if self.hanging_count:
            for h in self.hanging:
                if h[2]:
                    if h[2] <= self.timer_rate:
                        self.send(0x80 | h[0], h[1], 0)
                        h[2] = 0
                        self.hanging_count -= 1
                    else:
                        h[2] -= self.timer_rate
        ev = self.events
        while not self.abort:
            if self.idx >= len(ev):          # track without an end-of-track meta
                self.tracking = False
                if self.drv is not None:
                    self.drv.meta(0x2F)
                return
            e = ev[self.idx]
            t = self.last_event_time + (e.tick - self.last_event_tick) * self.psec
            if t > end:
                break
            hi = e.status & 0xF0
            if hi == 0x80:
                self.active_note(e.status & 0x0F, e.raw[0], False)
            elif hi == 0x90:
                self.active_note(e.status & 0x0F, e.raw[0], True)
            if not self.process_event(e):
                return
            if not self.abort:
                self.play_time = self.last_event_time = t
                self.play_tick = self.last_event_tick = e.tick
                self.idx += 1
        if not self.abort:
            self.play_time = end
            self.play_tick = (end - self.last_event_time) // self.psec + self.last_event_tick


# --- Part -------------------------------------------------------------------

class Part:
    def __init__(self, se, slot):
        self.se = se
        self.slot = slot
        self.player = None
        self.mc = None
        self.chan = 0
        self.on = False
        self.percussion = False
        self.instrument = None          # None | ('adlib', bytes30) | ('program', n)
        self.unassigned_instrument = False
        self.vol = self.vol_eff = 0
        self.pri = self.pri_eff = 0
        self.pan = self.pan_eff = 0
        self.transpose = self.transpose_eff = 0
        self.detune = self.detune_eff = 0
        self.pitchbend = 0
        self.pitchbend_factor = 0
        self.modwheel = 0
        self.pedal = False
        self.effect_level = 0
        self.chorus = 0

    # Instrument (instrument.cpp: Instrument_AdLib / Instrument_Program)
    def _instr_valid(self):
        i = self.instrument
        return i is not None and (i[0] == "adlib" or i[1] < 128)

    def _instr_send(self):
        k, v = self.instrument
        if k == "adlib":
            self.mc.customInstrument(v)
        else:
            self.mc.programChange(v)

    def setup(self, player):
        self.player = player
        self.percussion = False          # player->isMIDI() is false for 'ADL '
        self.on = True
        self.pri_eff = player.priority
        self.pri = 0
        self.vol = 127
        self.vol_eff = player.vol_eff
        self.pan = clamp(player.pan, -64, 63)
        self.transpose_eff = player.transpose
        self.transpose = 0
        self.detune = 0
        self.detune_eff = player.detune
        self.pitchbend_factor = 2
        self.pitchbend = 0
        self.effect_level = 64
        self.instrument = None
        self.unassigned_instrument = True
        self.chorus = 0
        self.modwheel = 0
        self.pedal = False
        self.mc = None

    def uninit(self):
        if not self.player:
            return
        self.off()
        self.player.remove_part(self)
        self.se.remove_suspended_part(self)
        self.player = None

    def off(self):
        if self.mc:
            self.mc.sustain(False)
            self.mc.allNotesOff()
            if not self.se.reassign_channel_and_resume_part(self.mc):
                self.mc.release()
            self.mc = None

    def clear_to_transmit(self):
        return self.mc is not None

    def send_all(self):
        if not self.clear_to_transmit():
            return
        mc = self.mc
        mc.pitchBendFactor(self.pitchbend_factor)
        mc.transpose(self.transpose_eff)
        mc.detune(self.detune_eff)
        mc.pitchBend(self.pitchbend)
        mc.volume(self.vol_eff)
        mc.sustain(self.pedal)
        mc.modulationWheel(self.modwheel)
        mc.panPosition(self.pan_eff + 0x40)
        if self._instr_valid():
            self._instr_send()
        mc.effectLevel(self.effect_level)
        mc.chorusLevel(self.chorus)
        mc.priority(self.pri_eff)

    def set_detune(self, detune):
        self.detune = detune
        self.detune_eff = clamp(detune + self.player.detune, -128, 127)
        if self.mc:
            self.mc.detune(self.detune_eff)

    def pitch_bend(self, value):
        self.pitchbend = value
        if self.mc:
            self.mc.pitchBend(value)

    def volume(self, value):
        self.vol = value
        self.send_volume(0)

    def send_volume(self, fade=0):
        v = ((self.vol + fade + 1) * self.player.vol_eff) & 0xFFFF
        self.vol_eff = v >> 7
        if self.mc:
            self.mc.volume(self.vol_eff)

    def set_pri(self, pri):
        self.pri = pri
        self.pri_eff = clamp(pri + self.player.priority, 0, 255)
        if self.mc:
            self.mc.priority(self.pri_eff)

    def set_pan(self, pan):
        self.pan = pan
        self.pan_eff = clamp(pan + self.player.pan, -64, 63)
        if self.mc:
            self.mc.panPosition(self.pan_eff + 0x40)

    def set_transpose(self, transpose, lo, hi):
        self.transpose = transpose
        self.transpose_eff = 0 if transpose == -128 else \
            transpose_clamp(transpose + self.player.transpose, lo, hi)
        if self.mc:
            self.mc.transpose(self.transpose_eff)

    def sustain(self, value):
        self.pedal = value
        if self.mc:
            self.mc.sustain(value)

    def modulation_wheel(self, value):
        self.modwheel = value
        if self.mc:
            self.mc.modulationWheel(value)

    def effect_level_(self, value):
        self.effect_level = value
        if self.mc:
            self.mc.effectLevel(value)

    def chorus_level(self, value):
        self.chorus = value
        if self.mc:
            self.mc.chorusLevel(value)

    def pitch_bend_factor(self, value):
        if value > 12:
            return
        self.pitch_bend(0)
        self.pitchbend_factor = value
        if self.mc:
            self.mc.pitchBendFactor(value)

    def set_onoff(self, on):
        if self.on != on:
            self.on = on
            if not on and self.mc:
                self.mc.sustain(False)
                self.mc.allNotesOff()

    def set_instrument_data(self, data):
        self.instrument = ("adlib", bytes(data[:30]))
        if self.clear_to_transmit():
            self._instr_send()

    def load_global_instrument(self, slot):
        self.se.copy_global_instrument(slot, self)
        if self.clear_to_transmit():
            self._instr_send()

    def program_change(self, value):
        self.instrument = ("program", value)
        if self.clear_to_transmit():
            self._instr_send()

    def note_on(self, note, velocity):
        if not self.on:
            return
        if self.unassigned_instrument and not self.percussion:
            self.unassigned_instrument = False
            if not self._instr_valid():
                return
        if self.mc and self._instr_valid():
            self.mc.noteOn(note, velocity)

    def note_off(self, note):
        if not self.on:
            return
        if self.mc:
            self.mc.noteOff(note)

    def all_notes_off(self):
        if self.mc:
            self.mc.allNotesOff()


# --- Player -----------------------------------------------------------------

class Hooks:
    def __init__(self):
        self.reset()

    def reset(self):
        self.jump = [0, 0]
        self.transpose = 0
        self.part_onoff = [0] * 16
        self.part_volume = [0] * 16
        self.part_program = [0] * 16
        self.part_transpose = [0] * 16

    def set(self, cls, value, chan=0):
        """HookDatas::set: cls 0 jump, 1 transpose, 2 part on/off, 3 part
        volume, 4 part program, 5 part transpose; chan 16 = all parts."""
        if cls == 0:
            if value != self.jump[0]:
                self.jump[1] = self.jump[0]
                self.jump[0] = value
            return 0
        if cls == 1:
            self.transpose = value
            return 0
        arr = {2: self.part_onoff, 3: self.part_volume, 4: self.part_program,
               5: self.part_transpose}.get(cls)
        if arr is None:
            return -1
        if chan < 16:
            arr[chan] = value
        elif chan == 16:
            arr[:] = [value] * 16
        return 0


class Fader:
    """ParameterFader (four per player)."""
    VOLUME, TRANSPOSE, SPEED = 1, 3, 4

    def __init__(self):
        self.param = 0
        self.dir = self.incr = self.ifrac = self.irem = 0
        self.ttime = self.cntdwn = self.state = 0


class Player:
    def __init__(self, se):
        self.se = se
        self.active = False
        self.id = 0
        self.parser = None
        self.parts = []                 # front = most recently allocated
        self.hook = Hooks()
        self.priority = 0x80
        self.volume = 0x7F
        self.vol_eff = 0
        self.pan = self.transpose = self.detune = 0
        self.speed = 128
        self.note_offset = 0
        self.track_index = 0
        self.loop_counter = 0
        self.loop_to_beat = self.loop_from_beat = 1
        self.loop_to_tick = self.loop_from_tick = 0
        self.scanning = False
        self.vol_chan = 0xFFFF
        self.faders = [Fader() for _ in range(4)]
        self.transition_timer = 0

    # -- lifecycle
    def start_sound(self, sound, song):
        self.parts = []
        self.active = True
        self.id = sound
        self._load_start_parameters(song)
        for f in self.faders:
            f.param = 0
        self.hook.reset()
        self.loop_to_beat = self.loop_from_beat = 1
        self.track_index = 0
        self.loop_counter = 0
        self.loop_to_tick = self.loop_from_tick = 0
        self.parser = Parser(self, song)
        self.parser.set_track(self.track_index)
        m = song.mdhd
        self.set_speed(m["speed"] if m and m["speed"] else 128)
        return True

    def _load_start_parameters(self, song):
        self.priority = 0x80
        self.volume = 0x7F
        self.vol_chan = 0xFFFF
        self.vol_eff = (self.se.channel_volume(0xFFFF) << 7) >> 7
        self.pan = self.transpose = self.detune = 0
        m = song.mdhd
        if m and m["used"]:
            self.priority = m["priority"]
            self.volume = m["volume"]
            self.pan = s8(m["pan"])
            self.transpose = s8(m["transpose"])
            self.detune = s8(m["detune"])
            self.speed = m["speed"]

    def clear(self):
        if not self.active:
            return
        if self.parser:
            self.parser.drv = None
        self.uninit_parts()
        self.se.player_stopped(self)
        self.active = False
        self.id = 0
        self.note_offset = 0
        self.speed = 128

    def uninit_parts(self):
        while self.parts:
            self.parts[0].uninit()

    def remove_part(self, part):
        if part in self.parts:
            self.parts.remove(part)

    def set_speed(self, speed):
        self.speed = speed
        if self.parser:
            self.parser.timer_rate = ((BASE_TEMPO_US * speed) >> 7) * self.se.tempo_factor // 100

    def set_volume(self, vol):
        if vol > 127:
            return -1
        self.volume = vol
        self.vol_eff = self.se.channel_volume(self.vol_chan) * (vol + 1) >> 7
        for p in self.parts:
            p.volume(p.vol)
        return 0

    # -- parts
    def get_active_part(self, chan):
        for p in self.parts:
            if p.chan == chan:
                return p
        return None

    def get_part(self, chan):
        p = self.get_active_part(chan)
        if p:
            return p
        p = self.se.allocate_part(self.priority)
        if not p:
            return None
        self.parts.insert(0, p)
        p.chan = chan
        p.setup(self)
        return p

    # -- MidiDriver interface the parser talks to
    def send(self, status, p1, p2):
        cmd, chan = status >> 4, status & 0x0F
        if cmd == 0x8:
            if not self.scanning:
                p = self.get_part(chan)
                if p:
                    p.note_off(p1)
            else:
                self.se.scan_notes[p1] &= ~(1 << chan)
        elif cmd == 0x9:
            p1 = (p1 + self.note_offset) & 0xFF
            if not self.scanning:
                p = self.get_part(chan)
                if p:
                    p.note_on(p1, p2)
            else:
                self.se.scan_notes[p1] |= 1 << chan
        elif cmd == 0xB:
            p = self.get_active_part(chan) if p1 == 123 else self.get_part(chan)
            if not p:
                return
            if p1 == 1:
                p.modulation_wheel(p2)
            elif p1 == 7:
                p.volume(p2)
            elif p1 == 10:
                p.set_pan(p2 - 0x40)
            elif p1 == 16:
                p.pitch_bend_factor(p2)
            elif p1 == 17:
                p.set_detune(p2 - 0x40)
            elif p1 == 18:
                p.set_pri(p2 - 0x40)
            elif p1 == 64:
                p.sustain(p2 != 0)
            elif p1 == 91:
                p.effect_level_(p2)
            elif p1 == 93:
                p.chorus_level(p2)
            elif p1 == 123:
                p.all_notes_off()
            elif p1 not in (0, 116, 117):
                self.se.warn("sound %d: invalid control change %d" % (self.id, p1))
        elif cmd == 0xC:
            p = self.get_part(chan)
            if p and p1 < 32:
                p.load_global_instrument(p1)
        elif cmd == 0xE:
            p = self.get_part(chan)
            if p:
                p.pitch_bend(((p2 << 7) | p1) - 0x2000)

    def meta(self, mtype):
        if mtype == 0x2F:
            self.clear()

    def sysex(self, msg):
        """Player::sysEx: msg = manufacturer + payload (F7 removed)."""
        if not msg or msg[0] != 0x7D:
            return
        self._sysex_scumm(msg[1:], len(msg) - 2)

    def _sysex_scumm(self, p, n):
        """sysexHandler_Scumm(player, p, len): p[0] = command code."""
        code, q = p[0], p[1:]
        dec = smf.decode_nibbles
        if code == 0:
            part = self.get_part(q[0] & 0x0F)
            buf = b"\0" + dec(q[1:], n - 1)
            if part:
                part.set_onoff(bool(buf[1] & 1))
                part.effect_level_(127 if buf[1] & 2 else 0)
                part.set_pri(s8(buf[2]))
                part.volume(buf[3])
                part.set_pan(s8(buf[4]))
                part.percussion = False
                part.set_transpose(s8(buf[5]), -12, 12)
                part.set_detune(s8(buf[6]))
                part.pitch_bend_factor(buf[7])
                self.se.copy_global_instrument(buf[8], part)
                if not part.mc:
                    part.mc = self.se.allocate_channel(part.pri_eff)
                    if not part.mc:
                        self.se.suspend_part(part)
                part.send_all()
        elif code == 1:
            part = self.get_part(q[0])
            if part:
                part.uninit()
        elif code == 2:
            self.uninit_parts()              # !_dynamicChanAllocation
        elif code == 16:
            part = self.get_part(q[0] & 0x0F)
            if part:
                if n in (62, 48):
                    part.set_instrument_data(dec(q[2:], n - 2))
                else:
                    part.program_change(254)
        elif code == 17:
            if n in (63, 49):
                self.se.global_instruments[q[2]] = bytes(dec(q[3:], n - 3)[:30]) \
                    if q[2] < 32 else None
        elif code == 33:
            pass                              # Part::set_param is a no-op
        elif code == 48:
            if not self.scanning:
                b = dec(q[1:], n - 1)
                self.maybe_jump(b[0], be16(b, 1), be16(b, 3), be16(b, 5))
        elif code == 49:
            b = dec(q[1:], n - 1)
            self.maybe_set_transpose(b)
        elif code in (50, 51, 52, 53):
            b = bytes((q[0] & 0x0F,)) + dec(q[1:], n - 1)
            {50: self.maybe_part_onoff, 51: self.maybe_set_volume,
             52: self.maybe_set_program, 53: self.maybe_set_transpose_part}[code](b)
        elif code == 64:
            for mid in q[1:1 + n - 1]:
                self.se.handle_marker(self.id, mid)
        elif code == 80:
            b = dec(q[1:], n - 1)
            self.set_loop(be16(b, 0), be16(b, 2), be16(b, 4), be16(b, 6), be16(b, 8))
        elif code == 81:
            self.loop_counter = 0
        elif code == 96:
            part = self.get_part(q[0] & 0x0F)
            if part:
                part.program_change(((q[1] & 15) << 12 | (q[2] & 15) << 8
                                     | (q[3] & 15) << 4 | (q[4] & 15)) & 0xFF)
        else:
            self.se.warn("sound %d: unknown SysEx command %d" % (self.id, code))

    # -- hooks
    def _hook_fires(self, cmd, armed):
        return not cmd or armed == cmd

    def maybe_jump(self, cmd, track, beat, tick):
        if cmd and self.hook.jump[0] != cmd:
            return
        if cmd and cmd < 0x80:
            self.hook.jump[0] = self.hook.jump[1]
            self.hook.jump[1] = 0
        self.se.log_event(self.id, "jump", hook=cmd, track=track, beat=beat, tick=tick)
        self.jump(track, beat, tick)

    def maybe_set_transpose(self, d):
        cmd = d[0]
        if cmd and self.hook.transpose != cmd:
            return
        if cmd and cmd < 0x80:
            self.hook.transpose = 0
        self.set_transpose(d[1], s8(d[2]))

    def _maybe_part(self, arr, d):
        cmd, chan = d[1], d[0]
        if cmd and arr[chan] != cmd:
            return None
        if cmd and cmd < 0x80:
            arr[chan] = 0
        return self.get_part(chan)

    def maybe_part_onoff(self, d):
        part = self._maybe_part(self.hook.part_onoff, d)
        if part:
            part.set_onoff(d[2] != 0)

    def maybe_set_volume(self, d):
        part = self._maybe_part(self.hook.part_volume, d)
        if part:
            part.volume(d[2])

    def maybe_set_program(self, d):
        part = self._maybe_part(self.hook.part_program, d)
        if part:
            part.program_change(d[2])

    def maybe_set_transpose_part(self, d):
        cmd, chan = d[1], d[0]
        if cmd and self.hook.part_transpose[chan] != cmd:
            return
        if cmd and cmd < 0x80:
            self.hook.part_transpose[chan] = 0
        self.part_set_transpose(chan, d[2], s8(d[3]))

    def set_transpose(self, relative, b):
        if b > 24 or b < -24 or relative > 1:
            return -1
        if relative:
            b = transpose_clamp(self.transpose + b, -7, 7)
        self.transpose = b
        for p in self.parts:
            p.set_transpose(p.transpose, -24, 24)
        return 0

    def part_set_transpose(self, chan, relative, b):
        if b > 24 or b < -24:
            return
        p = self.get_part(chan)
        if not p:
            return
        if relative:
            b = transpose_clamp(b + p.transpose, -7, 7)
        p.set_transpose(b, -24, 24)

    # -- player parameters (doCommand param 1)
    def set_hook(self, cls, value, chan):
        return self.hook.set(cls & 0xFF, value & 0xFF, chan & 0xFF)

    def set_priority(self, pri):
        self.priority = pri
        for p in self.parts:
            p.set_pri(p.pri)

    def set_pan(self, pan):
        self.pan = pan
        for p in self.parts:
            p.set_pan(p.pan)

    def set_detune(self, detune):
        self.detune = detune
        for p in self.parts:
            p.set_detune(p.detune)

    def beat_index(self):
        return self.parser.play_tick // TICKS_PER_BEAT + 1 if self.parser else 0

    def get_param(self, param, chan):
        b = lambda v: v & 0xFF
        if param == 0:
            return b(self.priority)
        if param == 1:
            return b(self.volume)
        if param == 2:
            return b(self.pan)
        if param == 3:
            return b(self.transpose)
        if param == 4:
            return b(self.detune)
        if param == 5:
            return self.speed
        if param == 6:
            return self.track_index
        if param == 7:
            return self.beat_index()
        if param == 8:
            return self.parser.play_tick % TICKS_PER_BEAT if self.parser else 0
        if param == 9:
            return self.loop_counter
        if param == 10:
            return self.loop_to_beat
        if param == 11:
            return self.loop_to_tick
        if param == 12:
            return self.loop_from_beat
        if param == 13:
            return self.loop_from_tick
        if 14 <= param <= 17:
            for p in self.parts:
                if p.chan == chan:
                    return {14: int(p.on), 15: p.vol, 16: -1, 17: p.transpose}[param]
            return 129
        if 18 <= param <= 23:
            h = self.hook
            c = chan & 0x0F
            return {18: h.jump[0], 19: h.transpose, 20: h.part_onoff[c],
                    21: h.part_volume[c], 22: h.part_program[c],
                    23: h.part_transpose[c]}[param]
        return -1

    def turn_off_parts(self):
        for p in self.parts:                     # !_dynamicChanAllocation
            if p.pedal:
                p.sustain(False)
        for p in self.parts:
            p.all_notes_off()

    def play_active_notes(self):
        for i in range(16):
            p = self.get_part(i)
            if p:
                for n in range(128):
                    if self.se.scan_notes[n] & (1 << i):
                        p.note_on(n, 80)

    def scan(self, totrack, tobeat, totick):
        """Seek with all controller/SysEx state applied on the way (the
        notes sounding at the target are restarted at velocity 80)."""
        if not self.active or not self.parser:
            return -1
        if tobeat == 0:
            tobeat = 1
        self.turn_off_parts()
        self.se.scan_notes = [0] * 128
        self.scanning = True
        if totrack != self.track_index:
            self.parser.jump_to_tick(0xFFFFFFFF, True)
        self.parser.set_track(totrack)
        if not self.parser.jump_to_tick((tobeat - 1) * TICKS_PER_BEAT + totick, True):
            self.scanning = False
            return -1
        self.scanning = False
        self.play_active_notes()
        if self.track_index != totrack:
            self.track_index = totrack
            self.loop_counter = 0
        return 0

    def add_parameter_fader(self, param, target, time):
        if param == Fader.VOLUME:
            if not time:
                self.set_volume(target)
                return 0
            start = self.volume
        elif param == Fader.TRANSPOSE:
            if not time:
                self.set_detune(target)
                return 0
            start = self.detune
        elif param == Fader.SPEED:
            if not time:                          # C divides by zero here
                return 0
            start = self.speed
        elif param == 127:
            for f in self.faders:
                f.param = 0
            return 0
        else:
            return 0
        best = None
        for f in self.faders:
            if f.param == param:
                best = f
                break
            elif not f.param:
                best = f
        if best is None:
            return -1
        best.param = param
        best.state = start
        best.ttime = best.cntdwn = time & 0xFFFF
        diff = target - start
        best.dir = 1 if diff >= 0 else -1
        best.incr = int(diff / time)              # C truncation
        best.ifrac = abs(diff) % time
        best.irem = 0
        return 0

    def is_fading_out(self):
        for f in self.faders:
            if f.param == Fader.VOLUME and f.ttime and \
                    self.volume + f.cntdwn * f.incr + \
                    int((f.irem + f.cntdwn * f.ifrac) / f.ttime) * f.dir == 0:
                return True
        return False

    def transition_parameters(self):
        self.transition_timer += BASE_TEMPO_US
        while self.transition_timer >= 16667:
            self.transition_timer -= 16667
            for f in self.faders:
                if not f.param:
                    continue
                mod = f.incr
                f.irem += f.ifrac
                if f.irem >= f.ttime:
                    f.irem -= f.ttime
                    mod += f.dir
                if not mod:
                    if not f.cntdwn:
                        f.param = 0
                    else:
                        f.cntdwn -= 1
                        if not f.cntdwn:
                            f.param = 0
                    continue
                f.state += mod
                if f.param == Fader.VOLUME:
                    if 0 <= f.state <= 127:
                        self.set_volume(f.state)
                        if f.state == 0:
                            self.clear()
                            return
                elif f.param == Fader.TRANSPOSE:
                    if -9216 <= f.state <= 9216:
                        self.set_detune(f.state)
                elif f.param == Fader.SPEED:
                    if 0 <= f.state <= 127:
                        self.set_speed(f.state)
                else:
                    f.param = 0
                if not f.cntdwn:
                    f.param = 0
                else:
                    f.cntdwn -= 1
                    if not f.cntdwn:
                        f.param = 0

    # -- position
    def jump(self, track, beat, tick):
        if not self.parser:
            return False
        if self.parser.set_track(track):
            self.track_index = track
        if not self.parser.jump_to_tick((beat - 1) * TICKS_PER_BEAT + tick):
            return False
        for p in self.parts:                       # turn_off_pedals
            if p.pedal:
                p.sustain(False)
        return True

    def set_loop(self, count, tobeat, totick, frombeat, fromtick):
        if tobeat + 1 >= frombeat:
            return False
        self.loop_counter = 0
        self.loop_to_beat = tobeat or 1
        self.loop_to_tick = totick
        self.loop_from_beat = frombeat
        self.loop_from_tick = fromtick
        self.loop_counter = count
        return True

    def position(self):
        """(track, beat, tick) the sequencer is at."""
        t = self.parser.play_tick if self.parser else 0
        return self.track_index, t // TICKS_PER_BEAT + 1, t % TICKS_PER_BEAT

    def on_timer(self):
        self.transition_parameters()
        if not self.active or not self.parser:
            return
        t = self.parser.play_tick
        beat, tick = t // TICKS_PER_BEAT + 1, t % TICKS_PER_BEAT
        if self.loop_counter and (beat > self.loop_from_beat or
                                  (beat == self.loop_from_beat and tick >= self.loop_from_tick)):
            self.loop_counter -= 1
            self.se.log_event(self.id, "loop", left=self.loop_counter,
                              to="%d.%03d" % (self.loop_to_beat, self.loop_to_tick))
            self.jump(self.track_index, self.loop_to_beat, self.loop_to_tick)
        self.parser.on_timer()


# --- IMuseInternal ----------------------------------------------------------

class IMuse:
    def __init__(self, driver, song_loader, music_volume=255, game="monkey2"):
        self.game = game
        self.driver = driver
        self.load = song_loader          # sound id -> smf.Song (or None)
        self.parts = [Part(self, i) for i in range(32)]
        self.players = [Player(self) for _ in range(8)]
        self.global_instruments = [None] * 32
        self.waiting = []                # _waitingPartsQueue
        self.master_volume = 255
        self.music_volume = music_volume
        self.tempo_factor = 100
        self.channel_vol = [127] * 8     # _channel_volume
        self.channel_vol_eff = [127] * 8
        self.volchan_table = [127] * 8
        self.scan_notes = [0] * 128      # Player::_active_notes (static, shared)
        # command queue (_cmd_queue[64], uint16 x 8 each)
        self.queue = [[0] * 8 for _ in range(64)]
        self.queue_pos = self.queue_end = 0
        self.queue_adding = False
        self.queue_cleared = False
        self.queue_sound = self.queue_marker = 0
        self.trigger_count = 0
        # Sound::_midiQueue (soundKludge) and VAR_SOUNDRESULT
        self.kludge_queue = []
        self.sound_result = 0
        self.ticks = 0                   # timer callbacks so far
        self.marker_log = []             # (callback, sound, marker id)
        self.event_log = []              # (callback, sound, kind, details)
        self.warnings = []
        driver.timer_proc = self.on_timer

    def warn(self, msg):
        if len(self.warnings) < 200:
            self.warnings.append(msg)

    def log_event(self, sound, kind, **kw):
        self.event_log.append((self.ticks, sound, kind, kw))

    def channel_volume(self, chan=0xFFFF):
        """get_channel_volume"""
        if chan < 8:
            return self.channel_vol_eff[chan]
        return (self.master_volume * self.music_volume // 255) // 2

    def _update_volumes(self):
        for p in self.players:
            if p.active:
                p.set_volume(p.volume)

    def set_master_volume(self, vol):
        if vol > 255:
            vol = 255
        if self.master_volume == vol:
            return 0
        self.master_volume = vol
        v = vol * self.music_volume // 255
        self.channel_vol_eff = [c * v // 255 for c in self.channel_vol]
        self._update_volumes()
        return 0

    def set_channel_volume(self, chan, vol):
        if chan >= 8 or vol > 127:
            return -1
        self.channel_vol[chan] = vol
        self.channel_vol_eff[chan] = self.master_volume * self.music_volume * vol // 255 // 255
        self._update_volumes()
        return 0

    def set_volchan(self, sound, volchan):
        r = self.volchan_table[volchan] if 0 <= volchan < 8 else -1
        if r == -1:
            return -1
        if r >= 8:
            p = self.find_player(sound)
            if p and p.vol_chan != (volchan & 0xFFFF):
                p.vol_chan = volchan
                p.set_volume(p.volume)
                return 0
            return -1
        best, num, sameid = None, 0, None
        for p in self.players:
            if p.active:
                if p.vol_chan == (volchan & 0xFFFF):
                    num += 1
                    if not best or p.priority <= best.priority:
                        best = p
                elif p.id == (sound & 0xFFFF):
                    sameid = p
        if sameid is None:
            return -1
        if best is not None and num >= r:
            best.clear()
        sameid.vol_chan = volchan
        sameid.set_volume(sameid.volume)
        return 0

    # -- sounds
    def find_player(self, sound):
        for p in self.players:
            if p.active and p.id == sound:
                return p
        return None

    def start_sound(self, sound):
        """startSound_internal"""
        song = self.load(sound)
        if song is None:
            return False
        if self.game == "monkey2":
            # ScummVM workarounds for bug #1410 (Scabb / Booty Island maps)
            if sound == 107 and self.sound_status(100, True) == 1:
                return False
            if sound == 100 and self.sound_status(107, True) == 1:
                self.stop_sound(107)
            if sound in (100, 115, 118) and self.sound_status(113, True) == 1:
                self.stop_sound(113)
        player = self.find_player(sound)
        if not player:
            pri = song.mdhd["priority"] if song.mdhd and song.mdhd["used"] else 128
            player = self._allocate_player(pri)
        if not player:
            return False
        player.clear()
        player.note_offset = 0
        ok = player.start_sound(sound, song)
        self.log_event(sound, "started")
        return ok

    def _allocate_player(self, priority):
        best, bestpri = None, 255
        for p in self.players:
            if not p.active:
                return p
            if p.priority < bestpri:
                best, bestpri = p, p.priority
        return best if bestpri < priority else None

    def stop_sound(self, sound):
        p = self.find_player(sound)
        if p:
            p.clear()
            return 0
        return -1

    def stop_all(self):
        self.clear_queue()
        for p in self.players:
            if p.active:
                p.clear()
        return 0

    def sound_status(self, sound, ignore_fadeouts=False):
        """getSoundStatus_internal: 1 playing, 2 queued to start at a marker."""
        if self.game != "monkey2":
            ignore_fadeouts = False
        for p in self.players:
            if p.active and (not ignore_fadeouts or not p.is_fading_out()):
                if sound == -1:
                    return p.id
                if p.id == (sound & 0xFFFF):
                    return 1
        if sound == -1:
            return 0
        i = self.queue_end
        while i != self.queue_pos:
            a = self.queue[i]
            if a[0] == COMMAND_ID and a[1] == 8 and a[2] == (sound & 0xFFFF):
                return 2
            i = (i + 1) % 64
        return 0

    # -- command queue (marker triggers)
    def clear_queue(self):
        self.queue_adding = False
        self.queue_cleared = True
        self.queue_pos = self.queue_end = 0
        self.trigger_count = 0
        return 0

    def enqueue_trigger(self, sound, marker):
        pos = self.queue_pos
        self.queue[pos][:3] = [TRIGGER_ID, sound & 0xFFFF, marker & 0xFFFF]
        pos = (pos + 1) % 64
        if self.queue_end == pos:
            self.queue_pos = (pos - 1) % 64
            return -1
        self.queue_pos = pos
        self.queue_adding = True
        self.queue_sound = sound
        self.queue_marker = marker
        return 0

    def enqueue_command(self, a, b, c, d, e, f, g):
        i = self.queue_pos
        if i == self.queue_end:
            return -1
        if a == -1:
            self.queue_adding = False
            self.trigger_count += 1
            return 0
        self.queue[i] = [COMMAND_ID] + [v & 0xFFFF for v in (a, b, c, d, e, f, g)]
        i = (i + 1) % 64
        if self.queue_end != i:
            self.queue_pos = i
            return 0
        self.queue_pos = (i - 1) % 64
        return -1

    def query_queue(self, param):
        if param == 0:
            return self.trigger_count
        if param == 1:
            return -1 if self.queue_end == self.queue_pos else self.queue[self.queue_end][1]
        if param == 2:
            return 0xFF if self.queue_end == self.queue_pos else self.queue[self.queue_end][2]
        return -1

    def pending_queue(self):
        """Human view of the queue: [(kind, values...)] from end to pos."""
        out, i = [], self.queue_end
        while i != self.queue_pos:
            a = self.queue[i]
            out.append(("trigger", a[1], a[2]) if a[0] == TRIGGER_ID else
                       ("command",) + tuple(_s16(v) for v in a[1:8]))
            i = (i + 1) % 64
        return out

    # -- doCommand
    def do_command(self, *args):
        """doCommand_internal(numargs, a): a[0] = param << 8 | cmd."""
        a = [int(v) for v in args] + [0] * (8 - len(args))
        r = self._do_command(a)
        cmd, param = a[0] & 0xFF, (a[0] >> 8) & 0xFF
        about = a[1] if (param == 0 and cmd in (8, 9, 13, 16)) or \
            (param == 1 and ((1 << cmd) & 0x783FFF or cmd == 14)) else 0
        self.log_event(about, "command", args=list(args), result=r)
        return r

    def _do_command(self, a):
        cmd, param = a[0] & 0xFF, (a[0] >> 8) & 0xFF
        if param == 0:
            if cmd == 6:
                return -1 if a[1] > 127 else self.set_master_volume((a[1] << 1) | (0 if a[1] else 1))
            if cmd == 7:
                return self.master_volume // 2
            if cmd == 8:
                return 0 if self.start_sound(a[1]) else -1
            if cmd == 9:
                return self.stop_sound(a[1])
            if cmd in (10, 11):
                return self.stop_all()
            if cmd == 13:
                return self.sound_status(a[1], True)
            if cmd == 16:
                return self.set_volchan(a[1], a[2])
            if cmd == 17:
                return self.set_channel_volume(a[1], a[2])
            if cmd == 18:
                if a[1] >= 8:
                    return -1
                self.volchan_table[a[1]] = a[2]
                return 0
            if cmd in (2, 3):
                return 0
            self.warn("doCommand(%s) unsupported" % a)
            return -1
        if param == 1:
            player = None
            if (1 << cmd) & 0x783FFF:
                player = self.find_player(a[1])
                if not player:
                    return -1
                if cmd in (11, 22):
                    part = player.get_part(a[2] & 0x0F)
                    if not part:
                        return -1
            if cmd == 0:
                return player.get_param(a[2], a[3])
            if cmd == 1:
                player.set_priority(a[2])
                return 0
            if cmd == 2:
                return player.set_volume(a[2])
            if cmd == 3:
                player.set_pan(a[2])
                return 0
            if cmd == 4:
                return player.set_transpose(a[2], a[3])
            if cmd == 5:
                player.set_detune(a[2])
                return 0
            if cmd == 6:
                # ScummVM workaround for bug #2242 (Rapp's ashes, sound 183)
                if self.game != "monkey2" or player.id != 183 or a[2] != 0:
                    player.set_speed(a[2] & 0xFF)
                return 0
            if cmd == 7:
                return 0 if player.jump(a[2], a[3], a[4]) else -1
            if cmd == 8:
                return player.scan(a[2], a[3], a[4])
            if cmd == 9:
                return 0 if player.set_loop(a[2], a[3], a[4], a[5], a[6]) else -1
            if cmd == 10:
                player.loop_counter = 0
                return 0
            if cmd == 11:
                part.set_onoff(a[3] != 0)
                return 0
            if cmd in (12, 20):
                return player.set_hook(a[2], a[3], a[4])
            if cmd == 13:
                return player.add_parameter_fader(Fader.VOLUME, a[2], a[3])
            if cmd == 14:
                return self.enqueue_trigger(a[1], a[2])
            if cmd == 15:
                return self.enqueue_command(a[1], a[2], a[3], a[4], a[5], a[6], a[7])
            if cmd == 16:
                return self.clear_queue()
            if cmd == 19:
                return player.get_param(a[2], a[3])
            if cmd == 21:
                return -1
            if cmd == 22:
                part.volume(a[3])
                return 0
            if cmd == 23:
                return self.query_queue(a[1])
            if cmd == 24:
                return 0
            self.warn("doCommand(%s) unsupported" % a)
            return -1
        return -1

    # -- Sound::soundKludge / processSoundQueues
    def sound_kludge(self, *items):
        """o5_soundKludge(items): [-1] runs the queued commands now, anything
        else is queued.  Returns the commands' results when it ran them."""
        if items and items[0] == -1:
            return self.process_sound_queue()
        self.kludge_queue.append(list(items))
        return None

    def process_sound_queue(self):
        results = []
        for items in self.kludge_queue:
            if items:
                self.sound_result = _s16(self.do_command(*items))
                results.append(self.sound_result)
        self.kludge_queue = []
        return results

    def player_stopped(self, player):
        self.log_event(player.id, "stopped")

    def handle_marker(self, sound, marker):
        self.marker_log.append((self.ticks, sound, marker))
        self.log_event(sound, "marker", id=marker)
        if self.queue_end == self.queue_pos or \
                (self.queue_adding and self.queue_sound == sound and marker == self.queue_marker):
            return
        p = self.queue[self.queue_end]
        if p[0] != TRIGGER_ID or sound != p[1] or marker != p[2]:
            return
        self.log_event(sound, "trigger_fired", marker=marker)
        self.trigger_count -= 1
        self.queue_cleared = False
        self.queue_end = (self.queue_end + 1) % 64
        while self.queue_end != self.queue_pos and \
                self.queue[self.queue_end][0] == COMMAND_ID and not self.queue_cleared:
            p = self.queue[self.queue_end]
            self.do_command(*p[1:8])            # uint16 values, as in C
            self.queue_end = (self.queue_end + 1) % 64

    # -- parts / channels
    def allocate_part(self, pri):
        best = None
        for p in self.parts:
            if not p.player:
                return p
            if pri >= p.pri_eff:
                pri = p.pri_eff
                best = p
        if best:
            best.uninit()
        return best

    def allocate_channel(self, prio):
        mc = self.driver.allocateChannel()
        if mc:
            return mc
        best = None
        for p in self.parts:
            if not p.percussion and p.mc and p.pri_eff <= prio:
                prio = p.pri_eff
                best = p
        if best:
            best.off()
            self.suspend_part(best)
            mc = self.driver.allocateChannel()
        return mc

    def suspend_part(self, part):
        for i, q in enumerate(self.waiting):
            if q.pri_eff > part.pri_eff:
                continue
            self.waiting.insert(i, part)
            return
        self.waiting.append(part)

    def remove_suspended_part(self, part):
        if part in self.waiting:
            self.waiting.remove(part)

    def reassign_channel_and_resume_part(self, mc):
        while self.waiting:
            part = self.waiting.pop(0)
            if part.player:
                part.mc = mc
                part.send_all()
                return True
        return False

    def copy_global_instrument(self, slot, part):
        if slot >= 32:
            return
        g = self.global_instruments[slot]
        part.instrument = ("adlib", g if g is not None else bytes(30))

    # -- clock
    def on_timer(self):
        self.ticks += 1
        for p in self.players:
            if p.active:
                p.on_timer()


# --- rendering --------------------------------------------------------------

class Renderer:
    """Driver + iMUSE + Nuked OPL, advanced one 250 Hz callback at a time."""

    def __init__(self, song_loader, rate=44100, chip=None):
        import sys
        from pathlib import Path
        import numpy as np
        sys.path.insert(0, str(TOOLS))
        import opl_nuked                      # tools/audio/opl_nuked.py
        self.np = np
        self.rate = rate
        self.chip = chip if chip is not None else opl_nuked.Chip(rate)
        self.driver = AdLibDriver(self.chip)
        self.imuse = IMuse(self.driver, song_loader)
        self._frac = 0

    def step(self):
        """One timer callback; returns the stereo int16 samples it spans."""
        self.driver.onTimer()
        self._frac += self.rate
        n, self._frac = divmod(self._frac, OPL_CALLBACK_HZ)
        return self.chip.generate(n)

    def busy(self):
        return any(p.active for p in self.imuse.players) or \
            any(v.part for v in self.driver.voices)

    def render(self, seconds, actions=(), tail=2.0):
        """Render up to `seconds`; `actions` = [(time_s, callable(imuse))].
        Stops `tail` seconds after the last player and voice went quiet."""
        np = self.np
        acts = sorted(actions, key=lambda a: a[0])
        out = []
        quiet = 0
        total = int(seconds * OPL_CALLBACK_HZ)
        ai = 0
        for k in range(total):
            while ai < len(acts) and acts[ai][0] * OPL_CALLBACK_HZ <= k:
                acts[ai][1](self.imuse)
                ai += 1
            out.append(self.step())
            if ai >= len(acts) and not self.busy():
                quiet += 1
                if quiet >= tail * OPL_CALLBACK_HZ:
                    break
            else:
                quiet = 0
        return np.concatenate(out) if out else np.zeros((0, 2), dtype=np.int16)
