# cc65 Compiler Gotchas (Hard-Won Knowledge)

## Build Commands
```bash
# Build PRG for disk
cl65 -t c64 -O -o game_cc65.prg game.c ui.c objects.c ...

# Build EasyFlash CRT (requires custom startup + Python builder)
make -f Makefile.crt
```

## EasyFlash Startup for cc65 (Critical)

Unlike Oscar64 which handles EasyFlash automatically, cc65 needs custom startup code:

1. **Startup runs in Ultimax mode** - only first 4KB RAM ($0000-$0FFF) accessible
2. **Must copy loader to safe RAM** before switching cart modes:
   - Use $0200 (cassette buffer) - safe in Ultimax and not touched by cc65 runtime
   - Do NOT use $0400 (screen RAM) - cc65 clears it during startup
   - Do NOT use $C000+ - floating/inaccessible in Ultimax mode
3. **Call KERNAL RESTOR ($FF8A)** before jumping to game - cc65 runtime needs proper I/O vectors
4. **Set BASIC pointers** ($2D/$2E, $AE/$AF) to end of game code for BSS/heap init

```asm
; Key startup sequence
        jsr $FF8A       ; KERNAL RESTOR - critical for cc65!
        jmp $080D       ; Jump to cc65 entry point (not $0801!)
```

## Memory Layout Gotcha

cc65 doesn't have automatic memory region management. Game code can extend into VIC bank memory if not careful.

- **Problem**: With bitmap at $2000-$3FFF, sprite data must not overlap
- **Solution**: Place sprites at $0800 (after screen RAM at $0400, before bitmap)

```c
// Current layout in VIC bank 0 ($0000-$3FFF):
#define SCREEN_RAM      0x0400      // 1KB screen RAM
#define SPRITE_BASE     0x0800      // Sprite data (7 sprites × 64 = 448 bytes)
#define BITMAP_ADDR     0x2000      // 8KB bitmap
```

## Performance Optimization (Critical)

cc65 generates slower code than Oscar64. Functions that run every frame need manual optimization:

**Problem symptoms**: Slowdown in specific rooms/views but not others

**Root causes identified**:
1. **Integer division is expensive** - `x / 160` uses library routine, very slow
2. **Linear searches** - O(n) lookups called every frame add up
3. **Function call overhead** - indirect access through functions slower than direct
4. **Type mixing** - u16/int comparisons may cause promotion overhead

### Optimizations

**1. Cache computed values**:
```c
// SLOW: multiplication every frame
int sprite_to_game_x(int sprite_x) {
    return (sprite_x - 24) / 2 + (current_view * GAME_WIDTH);
}

// FAST: cached offset updated only on view change
static int view_x_offset = 0;  // Set when view changes
int sprite_to_game_x(int sprite_x) {
    return ((sprite_x - 24) >> 1) + view_x_offset;
}
```

**2. Lookup tables instead of linear search**:
```c
// SLOW: O(n) search every call
const ObjectDef* obj_get_def(u8 obj_id) {
    const ObjectDef* def = object_defs;
    while (def->id != 0) {
        if (def->id == obj_id) return def;
        def++;
    }
    return 0;
}

// FAST: O(1) lookup table (built once at init)
static const ObjectDef* obj_def_lookup[MAX_OBJECTS];
const ObjectDef* obj_get_def(u8 obj_id) {
    if (obj_id >= MAX_OBJECTS) return 0;
    return obj_def_lookup[obj_id];
}
```

**3. Explicit short-circuit evaluation**:
```c
// Compiler may not optimize && well
if (game_x >= obj->x && game_x < obj->x + obj->w && ...)

// Explicit nesting ensures early exit
if (game_x >= obj->x) {
    if (game_x < obj->x + obj->w) {
        // ... continue checks
    }
}
```

**4. Direct array access instead of function calls**:
```c
// SLOW: function call overhead
ObjectState* state = obj_get_state(obj->obj_id);
if (state->owner == OWNER_ROOM) ...

// FAST: direct access
if (obj_state[obj->obj_id].owner == OWNER_ROOM) ...
```

## 256-Byte Array Boundary Bug (Critical)

cc65 has issues accessing `const` arrays at byte offsets >= 256. This manifests as:
- Characters/data appearing corrupted or invisible
- Only affects array elements past the 256-byte mark
- Elements at indices 0-31 (bytes 0-255) work fine

**Root cause**: cc65 generates 6502 indirect indexed addressing `LDA (ptr),Y` where Y is limited to 0-255. For larger offsets, the generated code may fail silently.

**Example**: A 512-byte font array where uppercase letters (A-Z) start at byte offset 264:
```c
// BROKEN: Uppercase letters at byte offsets 264+ don't render
static const u8 font_data[512] = { /* space through underscore */ };
return &font_data[(c - 32) * 8];  // 'A' = index 33, offset 264 - FAILS!

// FIXED: Split into separate arrays, each < 256 bytes
static const u8 font_upper[208] = { /* A-Z, 26 chars × 8 bytes */ };
static const u8 font_lower[208] = { /* a-z, 26 chars × 8 bytes */ };
static const u8 font_data[256] = { /* space through '?', 32 chars × 8 bytes */ };

if (c >= 'A' && c <= 'Z') return &font_upper[(c - 'A') * 8];  // OK
if (c >= 'a' && c <= 'z') return &font_lower[(c - 'a') * 8];  // OK
```

**Rule**: Keep `const` arrays under 256 bytes, or split into multiple smaller arrays.

## Local Variable Register Corruption Bug (Critical)

cc65 stores local variables in CPU registers when possible. These registers can be corrupted by function calls, causing the variable's value to change unexpectedly.

**Symptoms**:
- A local variable has correct value before a function call
- After the function returns, the variable has wrong value (often 0)
- Bug only manifests when multiple function calls use the same variable

**Example** (view switching code):
```c
// BROKEN: new_view gets corrupted by load_view()
u8 new_view = (actor_x >= 160) ? 1 : 0;
if (new_view != current_view) {
    load_view(new_view);      // After this call, new_view becomes 0!
    mask_load_view(new_view); // Receives wrong value
}

// FIXED: Save to fixed memory location before function calls
u8 new_view = (actor_x >= 160) ? 1 : 0;
if (new_view != current_view) {
    *(volatile u8*)0xCFEA = new_view;  // Save to memory
    load_view(*(volatile u8*)0xCFEA);
    mask_load_view(*(volatile u8*)0xCFEA);  // Read from memory
}
```

**Why it happens**: cc65 allocates `new_view` to a register (e.g., X or Y). Inside `load_view()`, that register gets reused for other purposes. When the function returns, the register no longer contains `new_view`'s value.

**Workarounds**:
1. **Fixed memory location**: Store variable to a known RAM address before calls
2. **Static variable**: Use `static` to force memory allocation (but wastes RAM)
3. **Volatile**: Mark variable as `volatile` (may not always work)
4. **Re-read after call**: Recalculate or re-read the value after each function call

**Rule**: When passing a local variable to multiple function calls in sequence, save it to a fixed memory location first.

## Function Pointers Broken in Multi-Bank ROM Setup (Critical)

When game code is split across multiple EasyFlash ROM banks and copied to RAM at startup, **cc65's function pointer indirect calls fail silently**.

**Symptoms**:
- Calling a function through a pointer hangs/crashes
- Direct calls to the same function work fine
- Border color debugging shows execution reaches the indirect call but never enters the target function
- JAM errors at addresses in the code region (e.g., `JAM at $9FCF`)

**Root cause**: Unknown. The function pointer addresses are correct (verified), the target code is valid, but cc65's indirect JSR mechanism fails when code has been copied from ROM banks to RAM. May be related to how cc65 generates indirect call sequences or zero-page usage.

**Example of broken code**:
```c
// ObjectDef contains function pointer
typedef void (*VerbHandler)(u8 obj_id, u8 target_id);
typedef struct {
    u8 id;
    VerbHandler verb_handler;  // Function pointer
} ObjectDef;

// This indirect call HANGS
if (def->verb_handler) {
    def->verb_handler(obj_id, target_id);  // Never reaches target!
}
```

**Working solution - Direct dispatch by ID**:
```c
// Replace function pointer call with direct dispatch
// Works because these are direct JSR calls, not indirect
if (obj_id == 40) { path_handler(obj_id, target_id); return 1; }
if (obj_id == 30) { street_handler(obj_id, target_id); return 1; }
if (obj_id == 50) { pirate_talk_handler(obj_id, target_id); return 1; }
```

**Key observations**:
- Issue occurs even with stack moved to completely separate memory area ($1C00-$2000)
- Issue occurs regardless of `__HIMEM__` and `__STACKSIZE__` settings
- Direct function calls (non-pointer) always work
- Only indirect calls through function pointers fail
- The function pointer value itself is correct - the call mechanism is broken

**Workaround rules**:
1. Avoid function pointers in data structures
2. Use switch/if-else dispatch on object/type IDs instead
3. If function pointers are essential, consider keeping all code in a single bank (not split)

**Memory saved**: Removing the `verb_handler` field from structs saves 2 bytes per entry, partially offsetting the dispatch code overhead.

## Executing cc65 Code Directly from EasyFlash ROM (Critical)

Code can execute directly from ROML ($8000-$9FFF) without copying to RAM, but cc65 has specific constraints that cause hangs if not followed.

**The Problem**: When cc65-compiled C code runs from ROM via a trampoline (bank in → JSR $8000 → bank out), certain instruction patterns fail silently.

### What Works in ROM
1. Simple memory reads/writes: `*(volatile u8*)0xD020 = value;`
2. Reading from fixed addresses: `rom_params->param_d`
3. Simple comparisons: `if (rom_params->param_d == 0)`
4. Array access with **constant** indices: `bmp_actors[0].flags = 0;`
5. **JSR instruction** to call functions

### What Does NOT Work in ROM
1. **JMP instruction** - hangs immediately, even though JSR works
2. **cc65 runtime calls** - any operation that generates JSR to runtime routines:
   - Variable array indexing: `bmp_actors[i].flags = 0;`
   - Local variables: `u8 func = rom_params->param_d;`
   - Complex expressions cc65 can't inline
3. **Tail-call optimization** - cc65 converts `func(); return;` to `jmp func`

**Why JMP Fails**: Unknown hardware/timing issue. The JMP target address is correct (verified via hex dumps), the function code is correct, but execution hangs. JSR to the same address works fine.

### Working Solution - Assembly Dispatcher with JSR
```asm
; rom_dispatch.s - Pure assembly, uses JSR not JMP
.segment "JUMPTAB"

_rom_actor_dispatch:
        lda ROM_PARAM_D
        cmp #ACTOR_FUNC_INIT
        bne not_init
        jsr _actor_init_impl    ; JSR works, JMP would hang!
        rts
not_init:
        cmp #ACTOR_FUNC_CREATE
        bne not_create
        jsr _actor_create_impl
        rts
not_create:
        ; ... more functions ...
        rts
```

### Working Solution - C Functions with Unrolled Constant Indices
```c
// BROKEN: Variable array indexing triggers cc65 runtime
void actor_destroy_impl(void) {
    u8 idx = rom_params->param_a;  // Local var = runtime call
    bmp_actors[idx].flags = 0;      // Variable index = runtime call
}

// WORKING: Unrolled with constant indices only
void actor_destroy_impl(void) {
    // No local variables - read param directly
    if (rom_params->param_a == 0) {
        bmp_actors[0].flags = 0;    // Constant index = OK
        actor_drawn[0] = 0;
    } else if (rom_params->param_a == 1) {
        bmp_actors[1].flags = 0;
        actor_drawn[1] = 0;
    } else if (rom_params->param_a == 2) {
        bmp_actors[2].flags = 0;
        actor_drawn[2] = 0;
    } else if (rom_params->param_a == 3) {
        bmp_actors[3].flags = 0;
        actor_drawn[3] = 0;
    }
}
```

### Working Solution - Calling Functions Without Local Variables
```c
// BROKEN: Local variables trigger cc65 runtime
void caller_in_rom(void) {
    u8 cell_x = *(volatile u8*)0xC804;  // Local var = FAILS
    u8 cell_y = *(volatile u8*)0xC805;
    some_function(0, cell_x, cell_y, 4);  // Won't work
}

// WORKING: Pass volatile reads directly as function arguments
void caller_in_rom(void) {
    // No local variables - pass memory reads directly
    some_function(0,
        *(volatile u8*)0xC804,  // cell_x read inline
        *(volatile u8*)0xC805,  // cell_y read inline
        ((*(volatile u8*)0xC806) == 0) ? 3 : 4,  // computed inline
        4);  // constant
    // This works because cc65 pushes args to stack without runtime calls
}
```

### Trampoline Pattern (in RAM at $0200)
```c
static const u8 trampoline_code[] = {
    0xA5, 0xFB,             // LDA $FB (bank number)
    0x8D, 0x00, 0xDE,       // STA $DE00 (select bank)
    0xA9, 0x07,             // LDA #$07 (16K mode)
    0x8D, 0x02, 0xDE,       // STA $DE02 (enable cart)
    0x20, 0x00, 0x80,       // JSR $8000 (call ROM dispatcher)
    0xA9, 0x04,             // LDA #$04 (cart off)
    0x8D, 0x02, 0xDE,       // STA $DE02 (disable cart)
    0x60                    // RTS
};
```

### ROM Module Build (romcode.cfg)
```
MEMORY {
    ZP:   start = $0002, size = $001A, type = rw;
    ROML: start = $8000, size = $2000, fill = yes, file = %O;
}
SEGMENTS {
    ZEROPAGE: load = ZP,   type = zp;
    JUMPTAB:  load = ROML, type = ro, start = $8000;
    CODE:     load = ROML, type = ro;
    RODATA:   load = ROML, type = ro;
}
```

### Key Rules for ROM Code
1. Use pure assembly dispatcher with explicit JSR (never JMP)
2. All C functions must use constant array indices only
3. Avoid local variables - read parameters directly from shared memory
4. Unroll loops - use if-else chains instead of for/while
5. Keep each function simple enough that cc65 doesn't generate runtime calls
6. **Use byte writes only** - 16-bit writes to RAM fail silently (see below)

### 16-bit RAM Writes Fail in ROM Context (Critical)

When C code executes from ROM (ROML/ROMH), **16-bit writes to RAM memory locations fail silently**. Byte writes work correctly.

**Symptom**: A 16-bit write like `*(volatile int*)0xC7D0 = 42;` does not modify the target memory - it remains at its previous value (often 0xFF from uninitialized RAM).

**Example**:
```c
// BROKEN: 16-bit write in ROM code
void rom_function(void) {
    *(volatile int*)0xC7D0 = 0;  // Does NOT write! Memory stays 0xFFFF
}

// WORKING: Use two byte writes
void rom_function(void) {
    *(volatile u8*)0xC7D0 = 0;   // Low byte - works
    *(volatile u8*)0xC7D1 = 0;   // High byte - works
}
```

**Root cause**: Unknown. Possibly related to how cc65 generates 16-bit store sequences that access zero page or use addressing modes incompatible with ROM banking state. Single-byte STA instructions work; the multi-byte store sequence does not.

**Workaround**: Always use byte-by-byte writes for RAM access from ROM code:
```c
// For 16-bit values, split into two byte writes:
*(volatile u8*)(addr) = value & 0xFF;      // Low byte
*(volatile u8*)(addr + 1) = value >> 8;    // High byte
```

### Complex Macro Comparisons Fail in ROM Context (Critical)

When C code executes from ROM, **comparing values read via complex macros fails silently** - the comparison always returns false, even when the values are equal.

**Symptom**: A comparison like `(VALUE_A == VALUE_B)` where VALUE_A and VALUE_B are macros that combine multiple byte reads, always evaluates to false even when the underlying values are identical.

**Example**:
```c
// Macros that combine byte reads into 16-bit values
#define STACK_0_LO (*(volatile u8*)0xCF20)
#define STACK_0_HI (*(volatile u8*)0xCF21)
#define STACK_1_LO (*(volatile u8*)0xCF22)
#define STACK_1_HI (*(volatile u8*)0xCF23)
#define STACK_0 ((int)(STACK_0_LO | (STACK_0_HI << 8)))
#define STACK_1 ((int)(STACK_1_LO | (STACK_1_HI << 8)))

// BROKEN: Comparison always returns false even when STACK_0 == STACK_1
void rom_function(void) {
    u8 result = (STACK_0 == STACK_1) ? 1 : 0;  // Always 0!
}

// WORKING: Read to temps first, then compare
void rom_function(void) {
    u8 lo_a = STACK_0_LO;
    u8 lo_b = STACK_1_LO;
    if (lo_a == lo_b) {
        u8 hi_a = STACK_0_HI;
        u8 hi_b = STACK_1_HI;
        if (hi_a == hi_b) {
            // Values are equal
            result = 1;
        } else {
            result = 0;
        }
    } else {
        result = 0;
    }
}
```

**Root cause**: Unknown. cc65 generates code that evaluates the macro expressions, but the comparison operation fails. The individual byte reads work (as confirmed by debug dumps), but the combined comparison does not evaluate correctly in ROM context.

**Workaround**: Break down complex comparisons into simple byte-level operations:
1. Read each byte to a separate temp variable at a fixed RAM address
2. Compare temps using simple `==`, `<`, or `>` operators
3. Combine results with if-else logic

This applies to:
- Equality checks (`==`, `!=`)
- Comparisons (`<`, `>`, `<=`, `>=`)
- Any operation that combines multiple volatile reads in a single expression

### Global Flags in Multi-Script Schedulers (Critical for VM)

When implementing a cooperative scheduler with multiple script slots, **avoid global halt flags** that affect ALL scripts when one completes.

**Symptom**: First script to complete (hit STOP) stops ALL other scripts from executing.

**Example**:
```c
// BROKEN: Global halt flag
#define VM_HALTED (*(volatile u8*)0xCF50)

void vm_step_impl(void) {
    if (VM_HALTED) return;  // This affects ALL slots!
    // ... execute opcode ...
}

// When Script C finishes:
case OP_STOP:
    VM_YIELD_FLAG = YIELD_STOP;
    VM_HALTED = 1;  // BUG! Now ALL scripts stop!
    break;

// WORKING: Use per-slot yield flag, not global halt
void vm_step_impl(void) {
    // No global halt check - scheduler handles slot states
    // ... execute opcode ...
}

case OP_STOP:
    VM_YIELD_FLAG = YIELD_STOP;  // Only affects current slot
    // NOTE: Do NOT set any global flag!
    break;
```

**Why it's subtle**: During single-script testing (Phase 1-3), the global halt works fine. It only breaks when multiple scripts run concurrently and one finishes before others.

**Rule**: In schedulers, manage script completion via per-slot state (RUNNING/INACTIVE), not global flags.

### Debugging Technique
Use border colors at each step to identify where execution hangs:
```c
*(volatile u8*)0xD020 = 2;  // Red = about to call
// ... do work ...
*(volatile u8*)0xD020 = 5;  // Green = completed
```

## Bank Layout for cc65 CRT

```
Bank 0 ROML: Cart header + first ~8KB of game code
Bank 0 ROMH: Startup code at $FC00
Bank 1-3:   Unused (legacy layout removed)
Bank 4 ROML: ROM code module (actor system, masking)
Bank 5-7:   Game code overflow
Bank 8:     Scroll ROM module
Bank 9-11:  Room 59 wide view + bundle + mask
Bank 12-16: Room 34 wide view + bundle + mask
Bank 17:    VM ROM module
Bank 18:    Bmptext ROM module
Bank 19-23: Room 33 wide view + bundle + mask
Bank 24:    Room 38 view/mask + bundle
Bank 25:    Name/message bank
Bank 26-28: Room 32 wide view + bundle + mask
Bank 29:    Room 41 view/mask + bundle
Bank 30-32: Room 28 wide view + bundle + mask
Bank 33:    Room 96 view + bundle
Bank 34+:   Global scripts (if present)
```

Game code is copied from ROM banks to RAM at $0801 during startup.

### Critical: Startup Code Must Copy All Overflow Banks

When game code grows, check that the startup code copies enough bytes from each overflow bank. The copy amount must match or exceed the actual bytes stored:

**Symptom**: Game starts but main() never runs, or random crashes. Border color stays default (light blue).

**Cause**: Startup copies fixed number of pages from each bank. If code grows past that limit, some code isn't loaded.

**Example fix in `ef_startup_cc65.s`**:
```asm
; If Bank 7 has 304 bytes of code:
ldx #1          ; BROKEN: Only copies 256 bytes
ldx #2          ; FIXED: Copies 512 bytes (enough for 304)
```

**Check during debugging**: If adding code causes mysterious crashes, check build output for bank sizes and compare with startup copy amounts.

### Stale CRT Build Artifacts (Critical)

**When `make` pipes output through `grep` or `head`, the CRT may not actually be rebuilt** even though the build appears to succeed. This happens because:

1. Piping `make` through `grep -E 'error|warning'` filters out ALL normal build output including `build_crt.py`
2. If `make` detects the CRT is up-to-date (stale timestamp), it silently skips the rebuild
3. The old CRT on disk may be from a completely different build session with different bank layout, code, or even a different `build_crt.py` version

**Symptom**: Game crashes immediately or shortly after boot, even though the code change is provably harmless (verified via binary diff of the .prg file). The crash behavior is consistent and doesn't change regardless of code modifications.

**Verification**: Check the CRT header name field at offset 0x20. Current `build_crt.py` writes `"SCUMM64 Game"`. If you see `"EasyFlash"` or another name, the CRT is stale.

**Rules**:
1. **Always run `make` without output pipes** when testing — use `make 2>&1 | tail -20` (not `| grep`)
2. After any confusion about crashes, do `make clean && make` to force a complete rebuild
3. When comparing builds, use `cmp -l file1.crt file2.crt` to verify only expected bytes differ
4. Save CRT copies immediately after the `make` that produces them — not in a separate step

## Gotcha #14: 16-bit OR Expression Corrupts High Byte

**Problem**: Assembling a 16-bit value from two volatile u8 reads using `low | (high << 8)` produces corrupted high bytes.

```c
// BROKEN: cc65 generates "ora ptr1+1" with stale X register value
u16 val = *(volatile u8*)0x03D5 | ((u16)(*(volatile u8*)0x03D6) << 8);
*(volatile int*)0xCF66 = val;
```

cc65 generates:
```asm
stx     ptr1+1      ; saves stale X from previous comparison
lda     $03D5
sta     $CF66       ; low byte OK
lda     $03D6
ora     ptr1+1      ; CORRUPTS high byte with stale X!
sta     $CF67       ; writes garbage
```

**Root cause**: cc65's optimizer inserts `stx ptr1+1` to save the X register from a previous `else if` comparison chain, then reuses it during the OR computation.

**Fix**: Write each byte separately:
```c
// CORRECT: byte-by-byte writes, no intermediate OR expression
*(volatile u8*)0xCF66 = *(volatile u8*)0x03D5;
*(volatile u8*)0xCF67 = *(volatile u8*)0x03D6;
```

**Symptom**: Ego and NPC sprites walked off-screen to the right. Walk target x was 3369 instead of 297 because high byte got OR'd with garbage (0x0D instead of 0x01).

**Rule**: NEVER use `lo | (hi << 8)` to assemble 16-bit values from volatile reads in an `else if` chain. Always write bytes directly.

## Memory Map Conflicts (Critical for ROM Parameters)

When multiple ROM modules and subsystems share the `$CF00-$CFFF` parameter area, **memory conflicts can cause subtle corruption** that manifests as completely unrelated bugs.

**Symptom**: A system that worked before starts behaving erratically after adding unrelated code. For example:
- Walk pathfinding goes haywire after text rendering
- Actor animations break after UI updates
- Scrolling glitches after inventory display

**Root cause**: Two subsystems use overlapping memory addresses. When one writes, it corrupts the other's state.

### Conflict Example: FONT_TMP vs WalkState

**Discovered conflict**:
- `bmptext_font.s`: `FONT_TMP = $CF80` (8 bytes, $CF80-$CF87)
- `walkbox_rom.c`: `WS_WAYPOINT_Y = $CF80-$CF81`, `WS_FINAL_X = $CF82-$CF83`, `WS_FINAL_Y = $CF84-$CF85`

**Symptom**: Clicking on hotspots caused actor to walk erratically instead of following shortest path. Walking to non-hotspot areas worked fine.

**Why**: Hovering over hotspots triggers verb text rendering → font data copied to FONT_TMP → corrupts walk destination coordinates → pathfinding uses garbage values.

**Fix**: Move FONT_TMP to `$CFB3-$CFBA` (after scroll helpers at $CFB0-$CFB2, before bfs_queue at $CFC0).

### Memory Map Reference ($CF00-$CFFF and Low RAM)

**RULE: Before adding new fixed-address variables, check BOTH tables below and
add your allocation. Every conflict so far was caused by two subsystems
independently claiming the same address without checking.**

**Low RAM allocations ($0200-$03FF):**

| Address Range | Owner | Notes |
|--------------|-------|-------|
| $0200-$0217 | ROM trampoline | 24-byte ROM call dispatcher |
| $0218-$022D | Walkbox Group 2 | snap_*, crossing_*, cross_overlap_* (22 bytes) |
| $022E-$0238 | verb_state | UI verb state (11 bytes, indices 0-10) |
| $0239-$0258 | VM locals | Per-slot local vars (4 slots × 4 locals × 2 bytes = 32 bytes) |
| $0259-$0263 | Camera state | target_x, panning, min/max_x, follow, pending_setcamera, setcamera_x |
| $0264-$026F | **FREE** | 12 bytes available |
| $0270-$0275 | Name bank params | ROM source offset, RAM dest, count |
| $0276-$027E | game_change_room temps | Params + sprite temps (9 bytes, game_change_room.s) |
| $027F | **FREE** | 1 byte available |
| $0280-$02C3 | Name bank helper | 68-byte RAM-resident ROM copier - DO NOT USE! |
| $02C4-$02D3 | Actor talk colors | 16 actors (ACTOR_TALK_COLOR_BASE); VM writes them directly, saved since SAV_VERSION 8 |
| $02D4 | VM_MSG_COLOR | Message display color |
| $02D5 | VM_MSG_ACTOR | Actor ID for print |
| $02D6 | VM_NPC0_WALK_ACTIVE | NPC slot 0 walk in progress |
| $02D7 | VM_NPC1_WALK_ACTIVE | NPC slot 1 walk in progress |
| $02D8 | NPC_SLOT0_ACTOR | SCUMM actor ID for NPC slot 0 |
| $02D9 | NPC_SLOT1_ACTOR | SCUMM actor ID for NPC slot 1 |
| $02DA-$02DB | npc1_x | NPC1 X position (int, volatile) |
| $02DC-$02DD | npc1_y | NPC1 Y position (int, volatile) |
| $02DE-$02DF | npc2_x | NPC2 X position (int, volatile) |
| $02E0-$02E1 | npc2_y | NPC2 Y position (int, volatile) |
| $02E2-$02E3 | npc1_target_x | NPC1 walk target X |
| $02E4-$02E5 | npc1_target_y | NPC1 walk target Y |
| $02E6-$02E7 | npc2_target_x | NPC2 walk target X |
| $02E8-$02E9 | npc2_target_y | NPC2 walk target Y |
| $02EA | npc1_walking | NPC1 walking flag |
| $02EB | npc2_walking | NPC2 walking flag |
| $02EC | VM_PENDING_PUTACT | PUTACT command pending (actor ID) |
| $02ED-$02EE | VM_PUTACT_X | PUTACT X position (int, low/high) |
| $02EF | VM_PUTACT_Y | PUTACT Y position |
| $02F0 | VM_PENDING_SETSTATE | SETSTATE command pending flag |
| $02F1-$02F2 | VM_SETSTATE_OBJ | SETSTATE object ID (lo/hi) |
| $02F3 | VM_SETSTATE_VALUE | SETSTATE new state value (0-15) |
| $02F4 | VM_GETSTATE_OBJ_LO | GETSTATE object ID low byte |
| $02F5 | VM_GETSTATE_OBJ_HI | GETSTATE object ID high byte |
| $02F6 | VM_GETSTATE_RESULT | GETSTATE result (0xFF=pending) |
| $02F7 | VM_GETACTOR_QUERY | 0=done, 1=getX, 2=getY |
| $02F8 | VM_GETACTOR_ID | Actor SCUMM ID to query |
| $02F9-$02FA | VM_GETACTOR_RESULT | Position result (16-bit, hi=0xFF=pending) |
| $02FB-$02FF | **FREE** | 5 bytes available |
| $0300-$0313 | C64 system vectors | IERROR, IMAIN, etc. - DO NOT USE! |
| $0314-$0315 | IRQ vector | Hardware IRQ - DO NOT USE! |
| $0316-$033F | C64 system area | BRK, NMI vectors, etc. - DO NOT USE! |
| $0340-$0349 | BFS_QUEUE | Pathfinding queue (10 bytes) |
| $034A-$0357 | Walkbox Group 1 | tmp_box_count, tmp_min/max_x/y, bfs_* temps |
| $0358-$035B | saved_actor_* | Saved actor x/y during walk_start |
| $035C-$03BF | MSG_BUFFER | Message text buffer (100 bytes) |
| $03C0-$03FF | NAME_OBJ_BUF | Object name lookup temp (64 bytes) |

**$CF00-$CFFF allocations:**

| Address Range | Owner | Notes |
|--------------|-------|-------|
| $CF00-$CF03 | ROM params | param_x (16-bit), param_y (16-bit) |
| $CF04-$CF07 | walk actor coords | actor_x, actor_y for walk_start |
| $CF08-$CF0B | ROM results | result, scroll_result2/3 (EPHEMERAL!) |
| $CF0C | MASK_ACTIVE | Mask system flag |
| $CF0D | PARAM_A | BFS start_box |
| $CF0E | ROM_PARAM_SCR_HI | Bmptext screen hi |
| $CF0F | PARAM_B | BFS end_box |
| $CF10-$CF17 | ACTOR_DRAW_* | Actor rendering temps |
| $CF1E-$CF1F | CURRENT_SCALE_VAL | Actor scaling |
| $CF20-$CF5F | VM state | Eval stack, script slots |
| $CF60-$CF6F | VM<->game comm | Pending room/walk/message |
| $CF70-$CF73 | Room script info | Entry/exit scripts, base |
| $CF74-$CF85 | WalkState | Walk active, path, waypoints, final coords |
| $CF86 | MASK_FRAME_CTR | Mask animation frame counter |
| $CF88-$CF8B | Bmptext ptrs | BMP_PTR, SCR_PTR (temp during render) |
| $CF8C-$CF8D | VM dialogue | VM_DIALOGUE_CMD, etc. |
| $CF90-$CF94 | **FREE** | Was walkbox temps, moved to $034A+ |
| $CF95-$CF9F | Phase 8 VM comm | VM_PENDING_PICKUP/SETOWN/GETOWN/FINDOBJ/WALKOBJ |
| $CF99-$CF9D | VM_GETOWN/FINDOBJ | GETOWN obj/result, FINDOBJ x/y/result (incl. $CF9E-$CF9F = FINDOBJ_RESULT) |
| $CFA1 | VM_WALK_ACTIVE | Walk active flag for WAITWALK |
| $CFA2-$CFA4 | LOADED_WALKDATA | Walkdata struct (box_count, boxes_ptr) |
| $CFA5-$CFA6 | VM_CUTSCENE_ACTIVE / _CNT | Cutscene mode flag + nesting counter |
| $CFA7-$CFA9 | VM_OVERRIDE_ADDR_LO/HI / VM_SKIP_REQUESTED | beginOverride/endOverride state, skip-requested flag |
| $CEF7-$CEF9 | VM_WALKOBJ_ACTOR + _LO/_HI | Walk-to-object pending (moved off $CFA7-$CFA9, where it aliased the override state) |
| $CFAA-$CFAD | VM_PENDING_STARTOBJ | startObject cmd (flag, obj_lo/hi, verb) |
| $CFAE-$CFB0 | VM_TALKCOLOR_ACTOR ($CFAF) | actorOps target actor; $CFAE/$CFB0 (ex TalkColor mailbox) retired |
| $CFB0-$CFB2 | scroll_rom HELPER | Bitmap offset lo/hi, screen column |
| $CFB3-$CFBA | bmptext FONT_TMP | Font rendering temps (8 bytes) |
| $CFAA-$CFBF | **FREE** | Was Walkbox Group 2, moved to $0218-$022D |
| $CFC0-$CFC9 | BFS_VISITED | Pathfinding visited flags (10 bytes) |
| $CFCA-$CFD2 | Walkbox Group 3 | crossing_cx/cy, update_next_box, bfs_temp_path |
| $CFD0-$CFD2 | ANIM_PARAM | Room animation cx, cy, frame_ptr (overlaps!) |
| $CFD3-$CFD6 | Walk temps | saved_actor_x/y for walk_start |
| $CFD5-$CFDE | BFS_PARENT | Pathfinding parent pointers (10 bytes) |
| $CFE0 | MASK_BPR | Mask bytes per row |
| $CFE6 | Bundle version | bmpactor_rom temp |
| $CFE8 | TEMP_HDR_SIZE | Bundle loader temp (ephemeral) |
| $CFEA-$CFEF | Scroll state | scroll_x, enabled, coarse, fine - DO NOT USE! |

### Walkbox Group 2 Conflicts (ACTIVE — $CFAA-$CFBF)

Walkbox Group 2 temps in `walkbox_asm.s` overlap with VM and rendering
variables added later. When pathfinding runs (player clicks to walk),
walkbox code writes to these addresses, potentially corrupting the
overlapping subsystem's state.

All 22 walkbox Group 2 temps have been moved from $CFAA-$CFBF to $0218-$022D
(low RAM, always accessible from ROM context). This eliminated all conflicts:
VM_PENDING_STARTOBJ, VM_PENDING_TALKCOLOR, scroll_rom HELPER, bmptext FONT_TMP,
and VM_PENDING_PUTACT (which caused the phantom NPC sprite bug).

**Critical conflicts resolved:**
- `$CFE8-$CFF1` was used by BFS_QUEUE, conflicting with scroll_x at `$CFEA` → moved to `$0340`
- `$CF95-$CF9D` was used by walkbox temps, conflicting with verb_state at `$CF95` → moved to `$034A`
- `$CFBC-$CFBF` was used by cross_overlap_*, conflicting with VM_PENDING_PUTACT → moved PUTACT to `$02EC`

### Zero Page Conflicts ($FB-$FC Reserved!)

**Critical**: The ROM call trampoline at $0200 uses **$FB for the bank number**. Assembly code running in ROM must NOT clobber $FB, or subsequent ROM calls will switch to garbage banks.

**Symptom**: Intermittent crashes, UI corruption, or "wrong code running" after a specific ROM function executes. Changing rooms or triggering other initialization may temporarily fix it.

**Example bug**: `vm_memset_range` used $FB-$FC as temporary pointers. After clearing memory, $FB contained an address low byte (e.g., $60) instead of the bank number (e.g., 17). The next ROM call read $FB, switched to bank $60, and executed garbage.

**Safe ZP locations for ROM assembly**:
- `$F7-$F8`: Safe scratch (used by vm_fetch.s)
- `$02-$1B`: Allocated to cc65 runtime (don't use in raw assembly)
- `$FB`: **RESERVED** - ROM call trampoline bank number

**Rule**: Before using any ZP location in assembly code, grep the codebase for existing usage. The trampoline's use of $FB is defined in `romcall.c` (`TRAMPOLINE_BANK = 0xFB`).

## PETSCII Character Encoding (Critical for Text Display)

cc65 for C64 uses **PETSCII encoding** by default, which has different character codes than ASCII:

| Character | ASCII | PETSCII (cc65 output) |
|-----------|-------|----------------------|
| 'A'-'Z' (uppercase in source) | 65-90 | 193-218 ($C1-$DA) - bit 7 SET |
| 'a'-'z' (lowercase in source) | 97-122 | 65-90 ($41-$5A) - same as ASCII uppercase! |
| Space-'?' | 32-63 | 32-63 (same) |

**Example**: The string literal `"Open"` compiles to bytes: `$CF, $50, $45, $4E, $00`
- 'O' → $CF (207 = 79 + 128, PETSCII uppercase)
- 'p' → $50 (80, PETSCII lowercase = ASCII 'P'!)
- 'e' → $45 (69, PETSCII lowercase = ASCII 'E'!)
- 'n' → $4E (78, PETSCII lowercase = ASCII 'N'!)

**Symptom**: Text displays in ALL CAPS instead of mixed case like "Open".

**Root cause**: If your font lookup code treats bytes 65-90 as uppercase (like ASCII does), PETSCII lowercase letters will display as uppercase.

**Fix for font lookup assembly**:
```asm
; Check bit 7 first to distinguish PETSCII upper from lower
_get_font_ptr_asm:
        tax                     ; Save original
        and #$80
        beq @petscii_lower      ; Bit 7 clear = lowercase

        ; Bit 7 SET = PETSCII uppercase (193-218 → mask to 65-90)
        txa
        and #$7F
        ; ... map to font_upper ...

@petscii_lower:
        ; Bit 7 CLEAR + 65-90 = PETSCII lowercase
        txa
        cmp #65
        bcc @check_basic
        cmp #91
        bcs @check_ascii_lower
        ; ... map to font_lower ...

@check_ascii_lower:
        ; 97-122 = ASCII lowercase (for compatibility)
        cmp #97
        bcc @use_space
        cmp #123
        bcs @use_space
        ; ... map to font_lower ...
```

**Key insight**: In PETSCII, bit 7 distinguishes case:
- Bit 7 SET + value in 65-90 range (after masking) = UPPERCASE
- Bit 7 CLEAR + value in 65-90 range = lowercase

### PETSCII for Binary Data Comparisons (Critical)

When comparing binary data (like magic bytes, file headers, etc.) in C code, **character constants use PETSCII encoding**.

**Symptom**: Comparison always fails even when data is correct.

**Example**:
```c
// BROKEN: 'N' = 0xCE in PETSCII, not 0x4E!
if (buf[0] != 'N' || buf[1] != 'M' || buf[2] != '6' || buf[3] != '4') {
    return 0;  // Always fails for ASCII "NM64"!
}

// WORKING: Use hex values for ASCII comparisons
if (buf[0] != 0x4E || buf[1] != 0x4D || buf[2] != 0x36 || buf[3] != 0x34) {
    return 0;  // Correctly matches ASCII "NM64"
}
```

**Rule**: For binary data comparisons, use hex values. Reserve character constants for PETSCII text.

## ZP $F0-$FF Used by cc65 Regbank (Critical)

The zero page range `$F0-$FF` is used by cc65 for its "regbank" - storing local variables and temporaries. **Do not use these addresses for passing parameters to assembly routines.**

**Symptom**: Values written to $F9-$FC (etc.) are corrupted by the time assembly code reads them.

**Example**:
```c
// BROKEN: $F9-$FC are regbank, cc65 will overwrite them
*(volatile u8*)0xF9 = offset_lo;
*(volatile u8*)0xFA = offset_hi;
__asm__("jsr helper");  // $F9/$FA are garbage by now!

// WORKING: Use non-ZP RAM for parameters
*(volatile u8*)0x0380 = offset_lo;
*(volatile u8*)0x0381 = offset_hi;
// Have assembly read from $0380+ instead
```

**Safe approach**: Use fixed RAM addresses ($0380+, $C0xx, etc.) for passing data between C and assembly. Have assembly copy to ZP internally if needed.

## Multiplication Triggers Runtime Calls (ROM Context)

In ROM code, **multiplication operations generate calls to cc65 runtime routines**, which fail because the runtime isn't accessible from ROM.

**Symptom**: Hang or crash when ROM code does `i * 6` or similar.

**Example**:
```c
// BROKEN: i * 6 calls __mulax (runtime)
for (i = 0; i < count; i++) {
    idx = 8 + i * 6;  // Crash in ROM!
    process(buf[idx]);
}

// WORKING: Use addition instead
idx = 8;
for (i = 0; i < count; i++) {
    process(buf[idx]);
    idx = idx + 6;  // No multiplication, no runtime call
}
```

**Rule**: In ROM code, replace multiplication with repeated addition or lookup tables.

## Assembly Functions Returning u8 Must Clear X Register (Critical)

In cc65's ABI, functions returning `unsigned char` (u8) store the result in A (low byte). However, **cc65 may use X as the high byte of a 16-bit return value**. If X contains garbage, the caller can generate a 16-bit store (`STA addr` + `STX addr+1`), corrupting the byte after the target address.

**Symptom**: Mysterious corruption of a fixed-address variable at `addr+1` whenever a nearby variable at `addr` is written. Appears as a phantom state that keeps getting "re-set" despite being cleared.

**Root cause example** (`vm_fetch_byte`):
```asm
_vm_fetch_byte:
        tax                     ; X = offset (INPUT - now garbage for return)
        ; ... compute address ...
        lda (ZP_PTR_LO),y      ; A = fetched byte (correct)
        rts                     ; BUG: X still has offset, not 0!
```

When C code does `(*(volatile u8*)0xCFB0) = vm_fetch_byte(n)`, cc65 generates:
```asm
        JSR _vm_fetch_byte      ; A = value, X = garbage
        STA $CFB0               ; Correct: stores value
        STX $CFB1               ; BUG: stores garbage to adjacent byte!
```

**Fix**: Always `ldx #0` before `rts` in assembly functions returning u8:
```asm
        lda (ZP_PTR_LO),y
        ldx #0                  ; cc65 ABI: high byte must be 0 for u8 return
        rts
```

**Rule**: Every hand-written assembly function that returns `u8`/`unsigned char` must set X=0 before returning. Audit all `__fastcall__` assembly functions for this.

## Software Stack Overflow into BSS (Historical, mostly resolved)

> **Current layout:** the cc65 software stack is `$19C8-$1AFF` (312 B,
> `__STACKSIZE__` = `$0138`, `__HIMEM__` = `$1B00`), inside the
> bundle-tail slack reclaimed when the bundle copier cap dropped 17→8
> pages.  Main BSS lives in HIRAM, so stack-into-BSS overflow is no longer
> structurally possible.  Just below the stack sit BSS2 (`str29_buf`,
> insult-fight reply table, from `$1900`) and a few linker-reserved
> mailbox bytes (`$19C2-$19C7`).  The stack was grown from 240 B after a
> measured peak of ≥ 284 B in deep game state (large inventory + wide-room
> scroll + dialogue render) corrupted what lay below; the margin is ~28 B.
> See `c64_4000.cfg`.
>
> The historical text below is preserved for context (the previous
> layout had the stack on top of BSS+CODE).

The cc65 software stack starts at `__HIMEM__` and grows **downward**. If code growth pushes BSS close to `__HIMEM__`, the stack can overflow into BSS within just a few function calls, silently corrupting static variables. There is no stack overflow protection.

**Symptom**: Main CPU JAM at seemingly random code addresses. The corrupted byte comes from re-copying wrong EasyFlash bank data over game code.

**Specific case**: Adding `verb_dispatch.s` (194 bytes of CODE) pushed BSS to end at `$BBF5`, leaving only 10 bytes of free stack space before `__HIMEM__` at `$BC00`. The stack immediately overwrote `trampoline_installed` (at `$BBF4`, second-to-last BSS byte), preventing the ROM call trampoline from being installed. Every `jsr $0200` then re-ran the startup copier instead of the trampoline, corrupting game code with a JAM opcode.

**Why it's subtle**: The trampoline at `$0200` is installed once during init via `install_trampoline()`. If `trampoline_installed` is corrupted back to 0 by the stack, the next ROM call checks the flag, sees 0, and re-runs the installation code path — which copies startup bank data over live game code instead of executing the trampoline dispatch. The JAM comes from a garbage byte in the copied data landing where an instruction should be.

**Fix (historical)**: Extended `__HIMEM__` from `$BC00` to `$C000` in `c64_4000.cfg` (MAIN size from `$7C00` to `$8000`). The `$BC00-$BFFF` range is unused RAM — safe to claim for the software stack. *Superseded: the stack moved out of MAIN entirely (now `$19C8-$1AFF`); see `c64_4000.cfg` and the post-streaming reclamation in `bundle_copier.s`.*

**Detection**: In VICE monitor, set `watch store 0200` and reset. If only ONE write occurs (the startup copy) and `install_trampoline` never writes the trampoline bytes (`A5 01 48...`), the stack has overflowed into BSS and corrupted `trampoline_installed`.

**Checking stack headroom (current layout)**: `__HIMEM__=$1B00`, stack floor at `$19C8` (312 B); the measured peak (≥ 284 B) leaves ~28 B. The bytes just below the floor (`$19C2-$19C7`) are live mailboxes, not a canary, so an overflow corrupts them silently: check `sp` (ZP `$02/$03`) in the VICE monitor at deep points instead.

**Rule**: If you raise `__STACKSIZE__`, you'll have to first relocate the mailbox bytes at `$19C2-$19C7` and shrink or relocate BSS2 (`$1900`, `c64_4000.cfg`).  Also make sure the new low watermark (`__HIMEM__ - __STACKSIZE__`) stays above `$1420` (bundle ceiling).

---

## Gotcha 15: cc65 Software Stack vs Cart ROMH Collision

> **Update:** This bug is structurally fixed — `sp` now
> lives at `$19C8-$1AFF` (312 B), well outside the cart shadow.  The
> historical description below applies to the old layout
> (stack at `$B800-$BFFF`).  It's kept here as a warning: do not move
> `__HIMEM__` back into `$A000-$BFFF` or into `$D000-$FFFF`.

**Problem (historical)**: The cc65 software stack (`sp` at ZP `$02/$03`) starts at `$C000` and grows downward. After a few levels of C function calls, `sp` points into the `$BFxx` range. In 16K cart mode (`$DE02=$07`), `$A000-$BFFF` is mapped to cart ROMH. On the C64, writes to this range always go to underlying RAM, but **reads return cart ROM data**. This means cc65 local variables are written to RAM but read back as ROM bytes (typically `$FF` fill).

**Symptom**: Any VM ROM function residing in ROMH (`$A000+`) that uses C local variables gets garbage (`$FF`) for all locals. The function appears to execute but produces wrong results. Debug stores to fixed RAM addresses work fine — only stack-relative reads (`LDA ($02),Y`) are affected.

**Why it's subtle**: Writes succeed (they go to RAM), so stepping through in a monitor shows the correct `STA` instructions executing. But the subsequent `LDA` from the same stack address returns cart ROM data, not what was written. Functions in ROML (`$8000-$9FFF`) are unaffected because ROML is mapped independently. Existing ROMH functions (like `vm_tick_impl`) may appear to work because cc65's `-O` optimizer keeps their locals in registers/ZP rather than the software stack — but this is fragile.

**Fix**: Wrap ROMH function calls with an `sp` redirect to always-RAM (e.g., `$C100` in the mask buffer, which is `$C000-$CFFF` and always RAM regardless of cart/ROM mapping):

```asm
; In dispatch table, before calling ROMH function:
lda $02         ; save sp low
pha
lda $03         ; save sp high
pha
lda #$00        ; redirect sp to $C100 (always RAM)
sta $02
lda #$C1
sta $03
jsr _my_romh_function
pla             ; restore sp
sta $03
pla
sta $02
```

**Memory regions in 16K cart mode** (`GAME=0, EXROM=0`, `$01=$37`):
| Range | Reads | Writes | Safe for cc65 stack? |
|-------|-------|--------|---------------------|
| `$0000-$7FFF` | RAM | RAM | Yes |
| `$8000-$9FFF` | Cart ROML | RAM | No (but sp never goes here) |
| `$A000-$BFFF` | **Cart ROMH** | RAM | **No — the bug** |
| `$C000-$CFFF` | RAM | RAM | **Yes — use this** |
| `$D000-$DFFF` | I/O | I/O | No |
| `$E000-$FFFF` | KERNAL | RAM | No |

**Affected dispatchers** (all need sp redirect): `vm/vm_dispatch.s`, `gfx/bmptext_dispatch.s`. The ROM trampoline at $0200 uses 16K mode (`$DE02=$07`) for ALL `rom_call` invocations, so this affects every ROM module that uses C code with the software stack — not just ROMH-resident code. Even ROML-only modules (like bmptext Bank 18) are affected because the 16K mode maps ROMH over the stack at $BFxx. The bmptext case was particularly insidious: `bmptext_segment_impl` appeared to execute normally (msg_active was set) but read ROMH garbage for all stack parameters, producing zero visible output.

## Gotcha 16: EasyFlash ROML Not Visible Without $01 LORAM=1

**Problem**: Setting `$DE02=$06` (8K mode) or `$DE02=$07` (16K mode) enables EasyFlash ROML at `$8000-$9FFF`. However, the C64 PLA maps ROML only when `$01` has **both** LORAM=1 **and** HIRAM=1 (PLA configs 11/15/27/31 — verified against VICE `src/c64/c64meminit.c`; this is not a VICE quirk, the hardware PLA equations gate ROML on `loram & hiram`). ROMH at `$A000` needs HIRAM=1. The game runs MAIN play at `$01=$35` (KERNAL out, since the high-RAM reclaim — was `$36` before 2026-07-25); in either value LORAM and/or HIRAM is 0, so cart reads return **RAM contents** instead of ROM. Corollary: there is NO `$01` value with cart ROM mapped and KERNAL out — cart-executing code always has KERNAL at `$E000` (see `docs/archive/plan_highram_reclaim.md` CORRECTION 2).

**Symptom**: Inline ASM that bank-switches to an EasyFlash bank and reads from `$8000+` gets stale RAM data instead of ROM contents. The bank switch appears to execute (writes to `$DE00`/`$DE02` succeed) but subsequent `LDA $80xx` reads ignore the cart. The border-color debug trick (`STA $D020` after the read) shows the wrong value.

**Fix**: Always set `$01=$37` (LORAM=1) before enabling EasyFlash cart mode, and restore `$01` afterwards:

```asm
    sei
    lda $01
    pha                     ; save $01
    lda #$37
    sta $01                 ; LORAM=1 — required for ROML visibility
    lda #BANK_NUM
    sta $DE00               ; select bank
    lda #$07
    sta $DE02               ; 16K mode (or $06 for 8K)
    ; ... read from $8000+ ...
    lda #$04
    sta $DE02               ; cart off
    pla
    sta $01                 ; restore $01
    cli
```

Every existing bank-switch routine in the codebase (`romcall.c` trampoline, `name_helper`, `bundle_copier.s`, `refill_from_ram`) already follows this pattern. The bug only appeared in newly written inline ASM in `game.c:get_room_info()` and `obj_class.s:lookup_room_bank()` which omitted the `$01=$37` step.

## Gotcha 17: Functions That Toggle `$01` Must Live in `$4000-$9FFF` (LOWCODE), Not `$A000-$BFFF`

**Problem**: This is the *executable code* corollary of Gotcha 15. The cc65 game's CODE segment in `c64_4000.cfg` spans `$4000-$BFFF`, so the linker can place a function anywhere in that range. But functions that follow Gotcha 16's pattern — `LDA #$37; STA $01` to enable LORAM=1 (BASIC ROM at `$A000-$BFFF`) for an EasyFlash bank read — will **overwrite their own code** the instant `STA $01` executes if the function itself happens to live in `$A000-$BFFF`. The CPU's next instruction fetch reads C64 BASIC ROM bytes instead of the function's intended next instruction. Execution continues through whatever BASIC ROM code happens to be at that address, almost always doing damage along the way.

**Symptom (the path that bit us)**: `_lookup_room_bank` was placed by the linker at `$A63D` (in the danger zone). It executed:
```
$A640: 78          SEI
$A641: A5 01       LDA $01
$A643: 48          PHA
$A644: A9 37       LDA #$37
$A646: 85 01       STA $01      ; BASIC ROM now mapped at $A000-$BFFF
$A648: A9 19       LDA #$19     ; intended: load bank 25 number
$A64A: 8D 00 DE    STA $DE00    ; intended: select bank
```
The instant `STA $01` retired, the next fetch at `$A648` no longer read the RAM byte `$A9` — it read **C64 BASIC ROM byte `$2B`** (an `ANC #` illegal opcode), then continued through more BASIC ROM bytes until it reached the BASIC `NEW`/`CLR` routine at `$A644`-`$A65A`. That routine does `STA ($2B),Y` against `VARTAB`, which is `$0000` in our environment because BASIC isn't initialized. The store wrote `0` to memory `$0000` (the CPU port DDR). With DDR = 0, the CPU port lines floated to their pull-up state and `$01` started reading back as `$17` — `LORAM=1` — which then made *every* subsequent JSR into `$A000-$BFFF` from any code path land in BASIC ROM. Eventually a cc65 runtime helper call (`JSR $B488` from `_rom_get_object_name`'s epilogue) hit the BASIC ROM byte `$22` (a JAM/KIL opcode) and VICE halted with the JAM dialog.

The crash address `$B488` was a complete red herring — the *real* corruption happened ~hundreds of opcodes earlier inside `_lookup_room_bank`, and the JAM only manifested when the now-permanently-corrupted memory map caused a benign cc65 runtime call to drop into BASIC ROM at an unfortunate offset.

**Why it's hard to debug**: Three layers of misdirection:
1. **The visible crash is far from the bug.** The DDR clobber persists silently; the JAM happens whenever the next unrelated `$A000-$BFFF` JSR runs. We initially looked at `_vm_set_box_flags` (the function whose RAM bytes happened to live at `$B488` in the game PRG), then the eval stack, then the `OP_LDG_INDEXED`/`OP_CALL_BG` opcode collision — none were the cause. They were all the wrong leaf.
2. **VICE shows the *currently mapped* bytes**, not the game PRG bytes you `Read`. When you `m $B488` after the crash, you see BASIC ROM bytes (because cart is off and LORAM=1), not the `48 18 98 65 02 ...` that `game_cc65.prg` actually contains at offset `$7488`. Both interpretations look like plausible 6502 code, which sent us chasing ghosts.
3. **The function appears safe in isolation.** If `_lookup_room_bank` is examined in source, it follows Gotcha 16's `$01=$37` recipe correctly — save, set, do work, restore. Nothing is wrong with the *function*; only its *placement* in memory is wrong, and the linker decides placement, not the source.

**Fix**: Functions that write `LORAM=1` must live in `LOWCODE` (`$4000-$9FFF`), where the BASIC ROM mapping at `$A000-$BFFF` doesn't shadow them.

For asm files (`.s`), put the function under `.segment "LOWCODE"`:
```asm
.segment "LOWCODE"
_lookup_room_bank:
        sei
        lda $01
        pha
        lda #$37
        sta $01                 ; safe — this code is at $40xx, not $A0xx
        ...
.segment "CODE"  ; switch back so subsequent functions stay in regular CODE
_other_function:
        ...
```

For C functions with inline asm (`.c`), use `#pragma code-name`:
```c
#pragma code-name(push, "LOWCODE")
RoomInfo* get_room_info(u8 scumm_id) {
    __asm__("lda #$37\n sta $01\n" ...);
    ...
}
#pragma code-name(pop)
```

**Audit rule**: any time you see `STA $01` (or write `$37` to `$01`) in inline ASM or a `.s` file, the enclosing function **must** be in `LOWCODE`. Grep for the pattern and check the `game.lbl` address of every match — anything `>= $A000` is broken and needs to move. The pattern to grep:
```bash
grep -rn 'sta $01\|STA \$01\|sta \\$01' src/game src/rom src/util src/gfx
```

**Related**: Gotcha 15 (cc65 software stack vs ROMH) is the data version of this bug. Gotcha 16 (LORAM=1 needed for ROML visibility) is the *prerequisite* that creates the danger pattern in the first place. Together, all three describe the constraints on inline-asm code that needs to bank-switch into EasyFlash banks while running from MAIN RAM in `$4000-$BFFF`.

**Defense**: A more robust fix would be to add a ca65 assertion or a Python build-time check that scans `game.lbl` for any function whose name matches a known "bank-switching" pattern (`*_bank*`, `*_lookup*`, `get_room_*`, etc.) and fails the build if its address is `>= $A000`. We don't currently do this — but if this gotcha bites again, that's the next mitigation.
