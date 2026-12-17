"""ScummVM's AdLib MIDI driver, ported to Python: iMUSE MidiChannel calls in,
OPL2 register writes out.

Mirrors audio/adlib.cpp (MidiDriver_ADLIB, AdLibPart, AdLibVoice, Struct10/11)
on the path MI2 / FOA take: OPL2 (no _opl3Mode), _scummSmallHeader false
(PROP_OLD_ADLIB = 0, so the 0xD69/0x411B envelope timer and the volume
lookup curves), no percussion channel (iMUSE never calls it for 'ADL ').

C integer widths are kept where they truncate: byte (& 0xFF), int8, int16,
uint16, and C's truncating division.  g_volumeLookupTable is 64 x 32 but
the C code can index rows past 63 (struct10Setup's `t & 0x7F`, a vol2 that
an envelope pushed above 63); those reads land in whatever follows the
table in memory, so they are emulated as 0 and counted in `oob_reads`.

The driver owns no clock: call on_timer() at OPL_CALLBACK_HZ and pull
samples from the chip in between (see imuse.Renderer).
"""

OPL_CALLBACK_HZ = 250              # OPL::OPL::kDefaultCallbackFrequency
BASE_TEMPO_US = 1000000 // OPL_CALLBACK_HZ   # MidiDriver_ADLIB::getBaseTempo


def u8(v):
    return v & 0xFF


def s8(v):
    v &= 0xFF
    return v - 256 if v & 0x80 else v


def s16(v):
    v &= 0xFFFF
    return v - 65536 if v & 0x8000 else v


def u16(v):
    return v & 0xFFFF


def cdiv(a, b):
    """C integer division (truncates toward zero)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


OP1 = (0, 1, 2, 8, 9, 10, 16, 17, 18)
OP2 = (3, 4, 5, 11, 12, 13, 19, 20, 21)

# (registerBase, shift, mask, inversion)
SET_PARAM = (
    (0x40, 0, 63, 63), (0xE0, 2, 0, 0), (0x40, 6, 192, 0), (0x20, 0, 15, 0),
    (0x60, 4, 240, 15), (0x60, 0, 15, 15), (0x80, 4, 240, 15), (0x80, 0, 15, 15),
    (0xE0, 0, 3, 0), (0x20, 7, 128, 0), (0x20, 6, 64, 0), (0x20, 5, 32, 0),
    (0x20, 4, 16, 0), (0xC0, 0, 1, 0), (0xC0, 1, 14, 0),
)
PARAM_TABLE1 = (29, 28, 27, 0, 3, 4, 7, 8, 13, 16, 17, 20, 21, 30, 31, 0)
MAX_VAL = (0x2FF, 0x1F, 0x7, 0x3F, 0x0F, 0x0F, 0x0F, 0x3,
           0x3F, 0x0F, 0x0F, 0x0F, 0x3, 0x3E, 0x1F, 0)
NUM_STEPS = (1, 2, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 21, 24, 30,
             36, 50, 64, 82, 100, 136, 160, 192, 240, 276, 340, 460,
             600, 860, 1200, 1600)
NOTE_FREQ = (
    90, 91, 92, 92, 93, 94, 94, 95, 96, 96, 97, 98, 98, 99, 100, 101,
    101, 102, 103, 104, 104, 105, 106, 107, 107, 108, 109, 110, 111, 111, 112, 113,
    114, 115, 115, 116, 117, 118, 119, 120, 121, 121, 122, 123, 124, 125, 126, 127,
    128, 129, 130, 131, 132, 132, 133, 134, 135, 136, 137, 138, 139, 140, 141, 142,
    143, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 157, 158, 159, 160,
    161, 162, 163, 165, 166, 167, 168, 169, 171, 172, 173, 174, 176, 177, 178, 180,
    181, 182, 184, 185, 186, 188, 189, 190, 192, 193, 194, 196, 197, 199, 200, 202,
    203, 205, 206, 208, 209, 211, 212, 214, 215, 217, 218, 220, 222, 223, 225, 226,
    228, 230, 231, 233, 235, 236, 238, 240, 242, 243, 245, 247, 249, 251, 252, 254,
)
VOLUME_TABLE = (
    0, 4, 7, 11, 13, 16, 18, 20, 22, 24, 26, 27, 29, 30, 31, 33,
    34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 44, 45, 46, 47, 47,
    48, 49, 49, 50, 51, 51, 52, 53, 53, 54, 54, 55, 55, 56, 56, 57,
    57, 58, 58, 59, 59, 60, 60, 60, 61, 61, 62, 62, 62, 63, 63, 63,
)

# createLookupTable(): LOOKUP[i][j] = i * (j + 1) >> 5, column 0 forced to 0
LOOKUP = [[0 if j == 0 else (i * (j + 1)) >> 5 for j in range(32)] for i in range(64)]

# g_gmInstruments[0]: what AdLibPart::init's programChange(0) loads.  iMUSE
# never sends a GM program to the AdLib driver (Instrument_AdLib::send uses
# sysEx_customInstrument), so the rest of the 128-entry table is unreachable.
GM_INSTRUMENT_0 = bytes((
    0xC2, 0xC5, 0x2B, 0x99, 0x58, 0xC2, 0x1F, 0x1E, 0xC8, 0x7C, 0x0A,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x23))


class Instrument:
    """AdLibInstrument, 30 bytes, field order as in the packed C struct."""
    __slots__ = ("modChar", "modLevel", "modAD", "modSR", "modWave",
                 "carChar", "carLevel", "carAD", "carSR", "carWave",
                 "feedback", "flagsA", "extraA", "flagsB", "extraB", "duration")

    def __init__(self, data):
        d = bytes(data) + bytes(30 - len(data))
        (self.modChar, self.modLevel, self.modAD, self.modSR, self.modWave,
         self.carChar, self.carLevel, self.carAD, self.carSR, self.carWave,
         self.feedback, self.flagsA) = d[:12]
        self.extraA = d[12:20]       # a b c d e f g h
        self.flagsB = d[20]
        self.extraB = d[21:29]
        self.duration = d[29]


class Struct10:
    __slots__ = ("active", "curVal", "count", "maxValue", "startValue", "loop",
                 "tableA", "tableB", "unk3", "modWheel", "modWheelLast",
                 "speedLoMax", "numSteps", "speedHi", "direction", "speedLo",
                 "speedLoCounter")

    def __init__(self):
        self.active = self.curVal = self.count = self.maxValue = 0
        self.startValue = self.loop = self.unk3 = self.modWheel = 0
        self.modWheelLast = self.speedLoMax = self.numSteps = self.speedHi = 0
        self.direction = self.speedLo = self.speedLoCounter = 0
        self.tableA = [0] * 4
        self.tableB = [0] * 4


class Struct11:
    __slots__ = ("modifyVal", "param", "flag0x40", "flag0x10", "s10")

    def __init__(self):
        self.modifyVal = self.param = self.flag0x40 = self.flag0x10 = 0
        self.s10 = None


class Voice:
    def __init__(self, channel):
        self.part = None
        self.next = self.prev = None
        self.waitForPedal = False
        self.note = 0
        self.channel = channel
        self.twoChan = 0
        self.vol1 = self.vol2 = 0
        self.duration = 0
        self.s10a, self.s11a = Struct10(), Struct11()
        self.s10b, self.s11b = Struct10(), Struct11()
        self.s11a.s10 = self.s10b
        self.s11b.s10 = self.s10a


class AdLibPart:
    """A MidiChannel of the AdLib driver (what an iMUSE Part's _mc points at)."""

    def __init__(self, owner, channel):
        self.owner = owner
        self.channel = channel
        self.voice = None
        self.pitchBend_ = 0
        self.pitchBendFactor_ = 2
        self.transposeEff = 0
        self.volEff = 0
        self.detuneEff = 0
        self.modWheel = 0
        self.pedal = False
        self.program = 0
        self.priEff = 127
        self.pan = 64
        self.allocated = False
        self.instr = Instrument(GM_INSTRUMENT_0)     # init(): programChange(0)

    def release(self):
        self.allocated = False

    def _retune(self):
        for v in self._voices():
            self.owner.noteOn(v.channel, u8(v.note + self.transposeEff),
                              (self.pitchBend_ * self.pitchBendFactor_ >> 6) + self.detuneEff)

    def _voices(self):
        v = self.voice
        while v:
            nxt = v.next
            yield v
            v = nxt

    def noteOff(self, note):
        self.owner.partKeyOff(self, note)

    def noteOn(self, note, velocity):
        self.owner.partKeyOn(self, self.instr, note, velocity)

    def pitchBend(self, bend):
        self.pitchBend_ = bend
        self._retune()

    def modulationWheel(self, value):
        self.modWheel = value
        for v in self._voices():
            if v.s10a.active and v.s11a.flag0x40:
                v.s10a.modWheel = s8(value >> 2)
            if v.s10b.active and v.s11b.flag0x40:
                v.s10b.modWheel = s8(value >> 2)

    def volume(self, value):
        self.volEff = u8(value)
        o = self.owner
        for v in self._voices():
            o.setParam(v.channel, 0, VOLUME_TABLE[o.lookup(v.vol2, self.volEff >> 2)])
            if v.twoChan:
                o.setParam(v.channel, 13, VOLUME_TABLE[o.lookup(v.vol1, self.volEff >> 2)])

    def panPosition(self, value):
        self.pan = value

    def pitchBendFactor(self, value):
        self.pitchBendFactor_ = value
        self._retune()

    def detune(self, value):
        self.detuneEff = s16(value)
        self._retune()

    def transpose(self, value):
        self.transposeEff = s8(value)
        self._retune()

    def priority(self, value):
        self.priEff = u8(value)

    def sustain(self, value):
        self.pedal = bool(value)
        if not value:
            for v in self._voices():
                if v.waitForPedal:
                    self.owner.mcOff(v)

    def allNotesOff(self):
        while self.voice:
            self.owner.mcOff(self.voice)

    def effectLevel(self, value):
        pass

    def chorusLevel(self, value):
        pass

    def customInstrument(self, data):
        """sysEx_customInstrument('ADL ', data, 30)."""
        if len(data) == 30:
            self.instr = Instrument(data)


class AdLibDriver:
    def __init__(self, chip):
        self.chip = chip            # .write(reg, val); None = record only
        self.reg = bytearray(256)   # _regCache (starts zeroed, so writes of 0 to a
                                    # fresh register are skipped, as in C)
        self.timer_proc = None
        self.timerCounter = 0
        self.timerIncrease = 0xD69
        self.timerThreshold = 0x411B
        self.voiceIndex = -1
        self.curNotTable = [0] * 9          # uint16
        self.channelTable2 = [0] * 9        # uint16
        self.voices = [Voice(i) for i in range(9)]
        self.parts = [AdLibPart(self, i + (1 if i >= 9 else 0)) for i in range(32)]
        self.randSeed = 1
        self.oob_reads = 0
        self.write(8, 0x40)
        self.write(0xBD, 0x00)
        self.write(1, 0x20)

    # --- infrastructure -----------------------------------------------------

    def write(self, reg, value):
        value &= 0xFF
        if self.reg[reg] == value:
            return
        self.reg[reg] = value
        if self.chip is not None:
            self.chip.write(reg, value)

    def lookup(self, row, col):
        """g_volumeLookupTable[row][col] with C's out-of-range reads -> 0."""
        if 0 <= row < 64 and 0 <= col < 32:
            return LOOKUP[row][col]
        self.oob_reads += 1
        return 0

    def lookupVolume(self, a, b):
        if b == 0:
            return 0
        if b == 31:
            return a
        if a < -63 or a > 63:
            return b * (a + 1) >> 5
        if b < 0:
            return self.lookup(-a, -b) if a < 0 else -self.lookup(a, -b)
        return -self.lookup(-a, b) if a < 0 else self.lookup(a, b)

    def randomNr(self, a):
        if self.randSeed & 1:
            self.randSeed = (self.randSeed >> 1) ^ 0xB8
        else:
            self.randSeed >>= 1
        return self.randSeed * a >> 8

    def allocateChannel(self):
        for p in self.parts:
            if not p.allocated:
                p.allocated = True
                return p
        return None

    def onTimer(self):
        if self.timer_proc:
            self.timer_proc()
        self.timerCounter += self.timerIncrease
        while self.timerCounter >= self.timerThreshold:
            self.timerCounter -= self.timerThreshold
            for v in self.voices:
                if not v.part:
                    continue
                if v.duration:
                    v.duration = s16(v.duration - 0x11)
                    if v.duration <= 0:
                        self.mcOff(v)
                        return          # sic: the C returns out of onTimer here
                if v.s10a.active:
                    self.mcIncStuff(v, v.s10a, v.s11a)
                if v.s10b.active:
                    self.mcIncStuff(v, v.s10b, v.s11b)

    # --- voices -------------------------------------------------------------

    def mcOff(self, voice):
        self.keyOff(voice.channel)
        tmp = voice.prev
        if voice.next:
            voice.next.prev = tmp
        if tmp:
            tmp.next = voice.next
        else:
            voice.part.voice = voice.next
        voice.part = None

    def mcIncStuff(self, voice, s10, s11):
        part = voice.part
        code = self.struct10OnTimer(s10, s11)
        if code & 1:
            p = s11.param
            if p == 0:
                voice.vol2 = u8(s10.startValue + s11.modifyVal)
                self.setParam(voice.channel, 0,
                              VOLUME_TABLE[self.lookup(voice.vol2, part.volEff >> 2)])
            elif p == 13:
                voice.vol1 = u8(s10.startValue + s11.modifyVal)
                if voice.twoChan:
                    self.setParam(voice.channel, 13,
                                  VOLUME_TABLE[self.lookup(voice.vol1, part.volEff >> 2)])
                else:
                    self.setParam(voice.channel, 13, voice.vol1)
            elif p == 30:
                s11.s10.modWheel = s8(s11.modifyVal)
            elif p == 31:
                s11.s10.unk3 = s8(s11.modifyVal)
            else:
                self.setParam(voice.channel, p, s10.startValue + s11.modifyVal)
        if code & 2 and s11.flag0x10:
            self.keyOnOff(voice.channel)

    def keyOff(self, chan):
        r = chan + 0xB0
        self.write(r, self.reg[r] & ~0x20)

    def struct10OnTimer(self, s10, s11):
        result = 0
        if s10.count:
            s10.count = s16(s10.count - 17)
            if s10.count <= 0:
                s10.active = 0
                return 0
        i = s10.curVal + s10.speedHi
        s10.speedLoCounter = u16(s10.speedLoCounter + s10.speedLo)
        if s10.speedLoCounter >= s10.speedLoMax:
            s10.speedLoCounter = u16(s10.speedLoCounter - s10.speedLoMax)
            i += s10.direction
        if s10.curVal != i or s10.modWheel != s10.modWheelLast:
            s10.curVal = s16(i)
            s10.modWheelLast = s10.modWheel
            i = self.lookupVolume(i, s10.modWheelLast)
            if i != s11.modifyVal:
                s11.modifyVal = s16(i)
                result = 1
        s10.numSteps = u16(s10.numSteps - 1)
        if not s10.numSteps:
            s10.active = u8(s10.active + 1)
            if s10.active > 4:
                if s10.loop:
                    s10.active = 1
                    result |= 2
                    self.struct10Setup(s10)
                else:
                    s10.active = 0
            else:
                self.struct10Setup(s10)
        return result

    def setParam(self, channel, param, value):
        if param <= 12:
            reg = OP2[channel]
        elif param <= 25:
            param -= 13
            reg = OP1[channel]
        elif param <= 27:
            param -= 13
            reg = channel
        elif param in (28, 29):
            value = (value - 15) if param == 28 else (value - 383)
            value *= 16
            self.channelTable2[channel] = u16(value)
            self.playNote(channel, self.curNotTable[channel] + value)
            return
        else:
            return
        base, shift, mask, inv = SET_PARAM[param]
        if inv:
            value = inv - value
        reg += base
        self.write(reg, (self.reg[reg] & ~mask) | (u8(value) << shift))

    def keyOnOff(self, channel):
        r = channel + 0xB0
        val = self.reg[r]
        self.write(r, val & ~0x20)
        self.write(r, val | 0x20)

    def struct10Setup(self, s10):
        b = s10.unk3
        f = s10.active - 1
        t = s10.tableA[f]
        e = NUM_STEPS[self.lookup(t & 0x7F, b)]
        if t & 0x80:
            e = self.randomNr(e)
        if e == 0:
            e += 1
        s10.numSteps = s10.speedLoMax = u16(e)
        if f != 2:
            c = s10.maxValue
            g = s10.startValue
            t = s10.tableB[f]
            d = self.lookupVolume(c, (t & 0x7F) - 31)
            if t & 0x80:
                d = self.randomNr(d)
            if d + g > c:
                h = c - g
            else:
                h = d
                if d + g < 0:
                    h = -g
            h -= s10.curVal
        else:
            h = 0
        s10.speedHi = s16(cdiv(h, e))
        if h < 0:
            h = -h
            s10.direction = -1
        else:
            s10.direction = 1
        s10.speedLo = u16(h % e)
        s10.speedLoCounter = 0

    def playNote(self, channel, note):
        note2 = u8((note >> 7) - 4)
        note2 = note2 if note2 < 128 else 0
        oct_ = note2 // 12
        oct_ = (7 << 2) if oct_ > 7 else (oct_ << 2)
        notex = note2 % 12 + 3
        old = self.reg[channel + 0xB0]
        if old & 0x20:
            old &= ~0x20
            if oct_ > old:
                if notex < 6:
                    notex += 12
                    oct_ -= 4
            elif oct_ < old:
                if notex > 11:
                    notex -= 12
                    oct_ += 4
        i = (notex << 3) + ((note >> 4) & 0x7)
        self.write(channel + 0xA0, NOTE_FREQ[i])
        self.write(channel + 0xB0, u8(oct_) | 0x20)

    def partKeyOff(self, part, note):
        v = part.voice
        while v:
            nxt = v.next
            if v.note == note:
                if part.pedal:
                    v.waitForPedal = True
                else:
                    self.mcOff(v)
            v = nxt

    def partKeyOn(self, part, instr, note, velocity):
        voice = self.allocateVoice(part.priEff)
        if not voice:
            return
        # linkMc
        voice.part = part
        voice.next = part.voice
        part.voice = voice
        voice.prev = None
        if voice.next:
            voice.next.prev = voice
        self.mcKeyOn(voice, instr, note, velocity)

    def allocateVoice(self, pri):
        best = None
        for _ in range(9):
            self.voiceIndex += 1
            if self.voiceIndex >= 9:
                self.voiceIndex = 0
            ac = self.voices[self.voiceIndex]
            if not ac.part:
                return ac
            if not ac.next and ac.part.priEff <= pri:
                pri = ac.part.priEff
                best = ac
        if best:
            self.mcOff(best)
        return best

    def mcKeyOn(self, voice, instr, note, velocity):
        part = voice.part
        voice.twoChan = instr.feedback & 1
        voice.note = note
        voice.waitForPedal = False
        voice.duration = instr.duration * 63
        vol1 = min(0x3F, (instr.modLevel & 0x3F) + self.lookup(velocity >> 1, instr.modWave >> 2))
        voice.vol1 = vol1
        vol2 = min(0x3F, (instr.carLevel & 0x3F) + self.lookup(velocity >> 1, instr.carWave >> 2))
        voice.vol2 = vol2
        c = part.volEff >> 2
        vol2 = VOLUME_TABLE[self.lookup(vol2, c)]
        if voice.twoChan:
            vol1 = VOLUME_TABLE[self.lookup(vol1, c)]
        self.setupChannel(voice.channel, instr, vol1, vol2)
        self.noteOnEx(voice.channel, u8(note + part.transposeEff),
                      part.detuneEff + (part.pitchBend_ * part.pitchBendFactor_ >> 6))
        if instr.flagsA & 0x80:
            self.mcInitStuff(voice, voice.s10a, voice.s11a, instr.flagsA, instr.extraA)
        else:
            voice.s10a.active = 0
        if instr.flagsB & 0x80:
            self.mcInitStuff(voice, voice.s10b, voice.s11b, instr.flagsB, instr.extraB)
        else:
            voice.s10b.active = 0

    def setupChannel(self, chan, instr, vol1, vol2):
        c = OP1[chan]
        self.write(c + 0x20, instr.modChar)
        self.write(c + 0x40, (instr.modLevel | 0x3F) - vol1)
        self.write(c + 0x60, ~instr.modAD)
        self.write(c + 0x80, ~instr.modSR)
        self.write(c + 0xE0, instr.modWave)
        c = OP2[chan]
        self.write(c + 0x20, instr.carChar)
        self.write(c + 0x40, (instr.carLevel | 0x3F) - vol2)
        self.write(c + 0x60, ~instr.carAD)
        self.write(c + 0x80, ~instr.carSR)
        self.write(c + 0xE0, instr.carWave)
        self.write(chan + 0xC0, instr.feedback)

    def mcInitStuff(self, voice, s10, s11, flags, ie):
        part = voice.part
        s11.modifyVal = 0
        s11.flag0x40 = flags & 0x40
        s10.loop = flags & 0x20
        s11.flag0x10 = flags & 0x10
        s11.param = PARAM_TABLE1[flags & 0xF]
        s10.maxValue = MAX_VAL[flags & 0xF]
        s10.unk3 = 31
        s10.modWheel = s8(part.modWheel >> 2) if s11.flag0x40 else 31
        p = s11.param
        if p == 0:
            s10.startValue = voice.vol2
        elif p == 13:
            s10.startValue = voice.vol1
        elif p == 30:
            s10.startValue = 31
            s11.s10.modWheel = 0
        elif p == 31:
            s10.startValue = 0
            s11.s10.unk3 = 0
        else:
            s10.startValue = self.getRegValueParam(voice.channel, p)
        # struct10Init
        s10.active = 1
        s10.curVal = 0
        s10.modWheelLast = 31
        s10.count = ie[0] * 63
        s10.tableA = [ie[1], ie[3], ie[5], ie[6]]      # b d f g
        s10.tableB = [ie[2], ie[4], 0, ie[7]]          # c e 0 h
        self.struct10Setup(s10)

    def getRegValueParam(self, chan, param):
        if param <= 12:
            channel = OP2[chan]
        elif param <= 25:
            param -= 13
            channel = OP1[chan]
        elif param <= 27:
            param -= 13
            channel = chan
        elif param == 28:
            return 0xF
        elif param == 29:
            return 0x17F
        else:
            return 0
        base, shift, mask, inv = SET_PARAM[param]
        val = (self.reg[channel + base] & mask) >> shift
        if inv:
            val = u8(inv - val)
        return val

    def noteOn(self, chan, note, mod):
        code = (note << 7) + mod
        self.curNotTable[chan] = u16(code)
        self.playNote(chan, s16(self.channelTable2[chan]) + code)

    def noteOnEx(self, chan, note, mod):
        code = (note << 7) + mod
        self.curNotTable[chan] = u16(code)
        self.channelTable2[chan] = 0
        self.playNote(chan, code)
