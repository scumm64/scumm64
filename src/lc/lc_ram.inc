; =============================================================================
; lc_ram.inc — limb compositor RAM ($0B48-$0BC3) and scratch, shared by the
; compositor bank code (lc/lc_bank.s) and the engine (game/lc_draw.s).
; docs/archive/design_runtime_limb_compositor.md §6.5.  Mirrored in rom/romcall.h
; (LC_RAM_*) for tools/checks/check_mem_collisions.py.
;
; $0B48-$0BC3.  Below: the wide-room mask helper (gfx/scroll_rom.s, installed
; at $0AC2 before every wide mask load) ends at $0B44, guarded by an assert at
; $0B48.  Above: VM_FACEOBJ_ACTOR at $0BC4.
;
; Scratch used only INSIDE a compositor call (SEI'd ROM call, nothing else
; runs): the canvas and decimation buffer in $0340-$03BF (the sprite-mask /
; walkbox-BFS temps, transient), and ZP $B0-$BF, saved to LC_ZPSAVE on entry
; and restored on exit.
; =============================================================================

; --- inputs (engine -> compositor) ---
LC_IN_COSTUME   = $0B48         ; costume id
LC_IN_NCHORE    = $0B49         ; chores to post (<= 4)
LC_IN_CHORES    = $0B4A         ; [4]
LC_IN_SET       = $0B4E         ; sprite set: 0 = sprites 1, 2, 5 (the ego's),
                                ;   1 = sprites 3, 4, 6 (lc_bank.s spr_set)
LC_IN_X         = $0B4F         ; .w actor x (game px)
LC_IN_Y         = $0B51         ; actor y (game px, low byte)

; --- placement scratch (transient, after the compose) ---
LC_PEN          = $0B52         ; $D015 bits of the placed cells
LC_PXX          = $0B53         ; $D01D bits
LC_PMSB         = $0B54         ; $D010 bits
LC_PX           = $0B55         ; .w
LC_PY           = $0B57
LC_SOFF         = $0B58         ; LC_IN_SET * 3
LC_IN_FACING    = $0B59         ; the actor's SCUMM direction (0 W, 1 E, 2 S,
                                ; 3 N): a costume baked for several facings
                                ; has one block each; lc_bank.s picks it

; --- limb state (persists between calls): one actor's, $0B5A-$0B84
; (LC_STATE_SIZE bytes, contiguous).  A second composited actor's lives in
; MAIN BSS; lc_draw.s swaps it in around that actor's call. ---
LC_STATE        = $0B5A
LC_LAY          = $0B5A         ; .w layout record (a miss reuses it; 0 = none)
LC_CUR          = $0B5C         ; [8] command index, $FF = hidden
LC_START        = $0B64         ; [8]
LC_END          = $0B6C         ; [8]
LC_ONCE         = $0B74         ; [8] 1 = play-once
LC_CODE         = $0B7C         ; [8] drawn cel code per limb, $7B = none
LC_STOP         = $0B84         ; stopped mask over limb indices
LC_STATE_SIZE   = LC_STOP + 1 - LC_STATE

; --- costume block fields (latched from the block header every call) ---
LC_NDRAWN       = $0B85
LC_NBODY        = $0B86
LC_INK          = $0B87
LC_PBODY        = $0B88         ; .w body limb index list
LC_PCH          = $0B8A         ; .w chores
LC_PCMD         = $0B8C         ; .w cmds
LC_PCEL         = $0B8E         ; .w celdir
LC_PHASH        = $0B90         ; .w hash

; --- loop state and scalars (transient) ---
LC_CELLI        = $0B94
LC_NCELL        = $0B95
LC_CDX          = $0B96
LC_CDY          = $0B97
LC_CMASK        = $0B98
LC_ACCX         = $0B99
LC_ACCY         = $0B9A
LC_LIMB         = $0B9B
LC_DVEC         = $0B9C         ; .w decimator vector
LC_QOFF         = $0B9E
LC_CAP          = $0B9F
LC_ROWSD        = $0BA0
LC_NCH          = $0BA1
LC_ZPSAVE       = $0BA2         ; [16] ZP $B0-$BF
LC_WB           = $0BB2
LC_H            = $0BB3
LC_ROWS         = $0BB4
LC_DX           = $0BB5
LC_DY           = $0BB6
LC_Y0           = $0BB7
LC_R0           = $0BB8
LC_K0           = $0BB9
LC_TMP          = $0BBA
LC_TMP2         = $0BBB
LC_HWB          = $0BBC
LC_ROWSV        = $0BBD
LC_FLG          = $0BBE
; Aliases: decode / lookup scratch, done before any cell is composed, shares
; bytes with the blit / X-expanded scalars.
LC_H1           = LC_DX
LC_H2           = LC_DY
LC_CHI          = LC_Y0
LC_ENTN         = LC_R0
LC_OP           = LC_K0
LC_IDX          = LC_HWB
LC_ACC          = LC_QOFF       ; .w (QOFF, CAP)
LC_T4           = LC_ROWSD      ; .w (ROWSD, NCH)

LC_OWNED        = $0BC1         ; sprite bits allocated to composited actors
                                ; (lc_draw.s): update_npcs / apply_npc_masks
                                ; leave an NPC slot alone while it holds one
LC_IN_FLAGS     = $0BC2         ; LC_F_* for this call
LC_RES_DIRTY    = $0BC3         ; 1 = the call recomposed the cells

LC_FUNC_COMPOSE = 0             ; $CF07 function id
LC_F_RESET      = 1             ; reset the limbs before the posts
LC_F_STEP       = 2             ; step the limbs after drawing (SCUMM: draw,
                                ; then animateCostume)
LC_F_FORCE      = 4             ; recompose even if the pose did not change
                                ; (the blocks were overwritten)

; Post ring under the KERNAL (rom/romcall.h LC_RING_*): every startAnimActor
; post, at CHORE_SERIAL & 7, so posts in one tick reach a composited actor in
; order.  Bank 17 / MAIN STORE; MAIN reads ($01=$35).
LC_RING_ACT     = $FFE3         ; [8]
LC_RING_CHORE   = $FFEB         ; [8]
LC_RING_MASK    = 7
CHORE_SERIAL    = $1FCD
