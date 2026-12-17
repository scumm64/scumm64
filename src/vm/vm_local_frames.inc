; vm_local_frames.inc — storage for SCUMM Local[7..MAX_LOCAL].
;
; A VM slot holds Local[0..6] natively (vm_local_tables.inc).  A script whose
; top local is 7 or more starts with OP_LOCALS, which gives its slot one
; FRAME of LOCAL_FRAME_BYTES (= 2*(MAX_LOCAL-6)) from a pool of LOCAL_FRAMES
; frames.  Both numbers are per game (game.json limits.max_local /
; local_frames -> game_limits.inc).  docs/archive/plan_vm_high_locals.md.
;
;   LF_BASE  $1D46-$1D9F  frames, LF_SIZE bytes (after the class-24 store)
;                         Inside saveload region 1, so a load overwrites it.
;   LF_MAP   $1FD0-$1FDF  slot -> frame: the frame's LOW address byte (every
;                         frame is in page >LF_BASE), 0 = no frame.
;
; Lifetime is LAZY — nothing frees a frame.  A frame is in use while some
; ACTIVE slot's map entry points at it; vm_find_and_init_slot clears the new
; slot's entry, and a slot only goes from inactive to active through that
; routine.  So stop, kill, room kill, freeze and cutscene paths need no
; hooks (the room kill in game/verb_dispatch.s is MAIN, which has no bytes).
; chainScript moves the entry to the new slot with the native locals
; (vm_chain_save/restore_locals), as SCUMM64's chain keeps all locals.
;
; Reads/writes:  vm_fetch.s local_ptr (OP_LDL/OP_STL), and the Bank-18
; OP_LDL/STL_INDEXED body (conv_local_indexed.s: ext_hi = 0 means "this
; slot's frame").  A missing frame reads 0 and drops writes, as an
; out-of-range index does — never another slot's storage.

.include "game_limits.inc"

LF_BASE   = $1D46
LF_SIZE   = 90
LF_MAP    = $1FD0

.assert LOCAL_FRAMES * LOCAL_FRAME_BYTES <= LF_SIZE, error, "local frames overflow $1D46-$1D9F"
.assert >(LF_BASE + LF_SIZE - 1) = >LF_BASE, error, "local frames must stay in one page"
.assert <LF_BASE <> 0, error, "a frame lo byte of 0 would read as 'no frame'"
