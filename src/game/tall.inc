; tall.inc — full-size characters (game.json "tall_sprites", GAME_TALL).
;
; A tall figure is 63 rows: a head cell 1:1 (rows 0-20) and a body whose 21
; rows the VIC shows twice ($D017, rows 21-62).  A frame's SHAPE is byte 63 of
; its head cell, which the VIC does not fetch:
;   0  normal, 42 rows, two cells
;   1  stretched: one body cell under the head (every NPC, a pooled ego)
;   2  T: two body cells side by side, centred under the head (the ego)
; tools/graphics/tall_sprites.py bakes them.  Placement reads the shape from the cell
; on SCREEN, masking from the TEMP frame, so a picture always goes with its
; own geometry.  Sprites: 0 pointer, 1-3 ego (head, left / only body cell,
; right body cell), 4/5 and 6/7 the NPC slots.

VIC_SPR_YEXP = $D017
SHAPE_T      = 2
TALL_FOOT    = 62               ; rows from a tall figure's top to its feet
EGO_SHAPE    = $087F            ; the shape bytes on screen: block 33,
NPC0_SHAPE   = $08FF            ;   35,
NPC1_SHAPE   = $097F            ;   37
TEMP_HEAD    = $0340            ; TEMP_UPPER
TEMP_SHAPE   = $037F            ; and of the frame in TEMP_UPPER
TEMP_THIRD   = $0B40            ; the T's right body cell before its blit (block 45)
THIRD_CELL   = $0B80            ; block 46
.assert .not GAME_XNPC, error, "tall_sprites and limits.extra_npc_sprites both use blocks 45/46"
.assert .not GAME_LIMB_COMP, error, "tall_sprites: $0B40-$0BBF is the limb compositor's"
