# Whole-game object state for EXT2 objects (`game/objbits.s`)

SCUMM keeps every object's state for the whole game
(`_objectStateTable`): leave a room and come back, and whatever was drawn
there is still drawn. SCUMM64 kept that only for compact ids (`< MAX_OBJECTS`,
the 472-byte `obj_state` table). Every other object — identity ids
`>= MAX_OBJECTS` and pool ids `CLASS_POOL_BASE + n` — lives in EXT2, the
40-slot side table that the room change clears. So their state reverted on
the next visit:

- **Room 11 (vista):** sink the ship with the catapult rock, walk down to room
  16 and back, and the ship is in the sea again. The sinking draws object 952
  (an image-only overlay) and sets a bit global; the global survives, 952's
  state did not. The pushed rock's "gone" patch (40126) came back the same way.
- **Room 12 (monkey head):** the open mouth is pool objects 40151..40156.

## Why EXT2 is not simply kept

Keeping EXT2's entries across rooms was tried first and rejected on data:
a measurement showed the SCUMM bar filling all 40 slots on
its own, and with carried entries the cart-2 chain ended at 38 entries with
86 refused appends (cart 3's `part_4` carried 21 entries in 53 events).
Carried entries starve busy rooms of slots for their animation frames.

## Design

One bit per object, "state != 0", in a fixed block carved off the top of
HIRAM (`OBJBITS_ADDR`, `OBJBITS_BYTES` from `tools/build/gen_game_limits.py`; MI1:
`$FC65`, 123 B, ids 236..995 and pool ids 40017..40235). Literal `setState`
values on these objects are only ever 0 or 1 (MI1 audit), so a bit loses
nothing. EXT2 stays per-room.

| When | Where | What |
|---|---|---|
| room change, before EXT2 is cleared | `_rom_objbits_exit` → Bank 18 `_objbits_exit_impl` (rom/objbits_rom.s) | each EXT2 entry sets or clears its bit, then EXT2 is emptied |
| new room, before the entry script | `_rom_objbits_seed` (PARAM_A = room) → Bank 18 `_objbits_seed_impl` | each object listed for the room whose bit is set is appended to EXT2 as state 1 + dirty |
| entry drain + live pass | `_objimg_draw_dirty`, then `_objimg_draw_live` (objimg mode 5) | draw the seeded objects; the live pass walks the room's OG row, so image-only objects (952, room 15's full lake) are redrawn too — it replaced `objimg_draw_revealed`, which walked the hotspot list |
| save / load | saveload.s, SAV_VERSION 10 | the bits go through `OBJBITS_STAGE` (`$C9F4`, mask-copier scratch time-share): HIRAM reads as KERNAL ROM inside the IEC window. A v5..v9 file loads with the bits clear. Every load empties EXT2, or the room change that follows would write the pre-load room's states over the loaded bits. |
| boot | vm_fetch.s `boot_seed` | zeroed (the block is outside cc65 BSS) |

Seeding before the entry script means the scripts see the object exactly as
if it had never left: `getState` finds it in EXT2, and a `drawObject` family
clear can reset it. It runs before `rom_persist_inject`, whose `setState`
then finds the seeded entry instead of appending a duplicate.

### Where the code lives (MAIN is the scarce budget)

The logic runs in **Bank 18** (conv path, ids `$62`/`$63`, SEI held). Bank
18's ROML free tail is not harvested by the objimg packer, so it costs no
object images — Bank 4 was tried first and its tail IS harvested: an
849-byte table there cost cart 1 a net 15 skipped object images (11 with the
run-length table). MAIN keeps only:

- `objbits_io` (game/objbits.s, LOWCODE, 23 B, self-modifying): ROM code
  cannot see HIRAM while the cart is mapped, so it calls this RAM helper,
  which drops `$01` to `$35` for one read-modify-write. build_crt.py patches
  its address into Bank 18's `_objbits_io_jmp`.
- two ROM-call wrappers (romcall_asm.s) and the save staging (saveload.s).

The per-room list is `_objbits_tab`, appended by build_crt.py
(`build_objbits_table`) at the module's end: rows `{room, nruns, nruns x
(start id u16, count u8)}`, alias redirect rows `{alias, $FF, parent}` first
(the OG index's convention), 0 terminator. It lists the persistable objects
that have an object image on the cart (from the sidecars, before packing):
drawing is what the seed is for; a persisted object without an image only
matters to `getState`, and the cross-room reads are the persist allowlist's.
MI1: cart 1 221 B, cart 2 224 B, cart 3 78 B.

Measured cost (release cart 2, when added): MAIN 1004 -> 917 B free (87 B;
the all-MAIN first version cost 299 B); Bank 18 ROML ~0.6 KB of its free
tail (code + table; ~909 B left); no object images.

## Limits

- A cross-room `getState` on an object that is not in the current room still
  reads 0 (it is not in EXT2). Objects read that way stay in the persist
  allowlist (`gfx/conv_persist.s`), which is unchanged.
- A room whose persisted objects exceed EXT2's free slots drops the excess
  seeds (same failure class as today's overflow).
- **drawObject-POSITIONED entries (state bit 6) are never persisted**:
  the exit sync clears their bit. Only the metarooms (forest
  58, hell maze 39) position objects, and their scripts park and re-stamp
  every piece on every visit. A seed would put the piece in EXT2 ahead of
  the script's park block, in ascending-id order, and the park order IS the
  drain's paint order (build_room.py `reorder_park_blocks`). On a second
  forest visit that painted the raised ravine bridge (502) under tile 650,
  so screen 209 looked crossable. A seed also draws at the baked bbox, not
  where the piece was stamped.
- Opt-in per game (`game.json` `limits.object_state_bits`): the bits come out
  of HIRAM, so a game enables it once its BSS is known to fit. MI1 only for
  now; Loom and Indy3 keep SAV_VERSION 9.
