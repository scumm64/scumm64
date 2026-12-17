# SCUMM64 documentation

Start with the [README](../README.md), then [getting_started.md](getting_started.md).
Contributors: [CONTRIBUTING.md](../CONTRIBUTING.md) has the project rules.

## Using SCUMM64

| Document | What |
|---|---|
| [getting_started.md](getting_started.md) | from your original disks to a cartridge |
| [recipes.md](recipes.md) | the recipe format: curation layered over a vanilla build |
| [known_limitations.md](known_limitations.md) | known divergences from the original games, with workarounds |

## Reference

| Document | What |
|---|---|
| [architecture.md](architecture.md) | the engine: display, coordinates, actors, z-masking, VM, memory map |
| [toolchain.md](toolchain.md) | the build pipeline, converters and tools, bank layout |
| [room_bundles.md](room_bundles.md) | the room bundle format |
| [object_state_bits.md](object_state_bits.md) | whole-game object state |
| [music.md](music.md) | AdLib → SID music conversion |
| [sprite_retouch.md](sprite_retouch.md) | sprite pixel retouch |
| [easyflash.md](easyflash.md) | programming the EasyFlash cartridge |
| [cc65-gotchas.md](cc65-gotchas.md) | cc65 compiler pitfalls |
| [debugging.md](debugging.md) | debugging in VICE, replays, profiling |

## Plans and design notes (`plans/`)

Work that is open, parked or still evolving. Each note has a status line at
the top.

**Per game**

| Document | What |
|---|---|
| [plan_loom_ega_v3.md](plans/plan_loom_ega_v3.md) | Loom EGA (SCUMM v3) |
| [plan_loom_german.md](plans/plan_loom_german.md) | Loom EGA, German release |
| [plan_mi2_hub_carts.md](plans/plan_mi2_hub_carts.md) | Monkey Island 2: one cart per island |
| [plan_zak_fmtowns_v3.md](plans/plan_zak_fmtowns_v3.md) | Zak McKracken, FM-Towns (SCUMM v3) |
| [plan_indy3_ega_v3.md](plans/plan_indy3_ega_v3.md) | Indiana Jones and the Last Crusade, EGA (SCUMM v3) |
| [plan_indy4_dos_v5.md](plans/plan_indy4_dos_v5.md) | Indiana Jones and the Fate of Atlantis, DOS floppy (SCUMM v5) |
| [plan_engine_gap_ranking.md](plans/plan_engine_gap_ranking.md) | engine gaps for the newer games, ranked by size |

**Engine and build**

| Document | What |
|---|---|
| [plan_perf_backlog.md](plans/plan_perf_backlog.md) | performance backlog, measured and ranked |
| [plan_camera_snap_scroll.md](plans/plan_camera_snap_scroll.md) | the follow camera |
| [plan_reu_scroll_shift.md](plans/plan_reu_scroll_shift.md) | REU-assisted scrolling |
| [plan_high_global_overflow_page.md](plans/plan_high_global_overflow_page.md) | SCUMM globals above 255 |
| [plan_cutscene_freeze_per_script.md](plans/plan_cutscene_freeze_per_script.md) | per-script cutscene freeze |
| [plan_text_compression.md](plans/plan_text_compression.md) | text compression for global-script messages |
| [sentence_pipeline_latency.md](plans/sentence_pipeline_latency.md) | where a click's passes go |
| [finding_script_scan_sc_header_offby1.md](plans/finding_script_scan_sc_header_offby1.md) | open: `script_scan.py` reads global scripts one byte late |

**Graphics, actors and presentation**

| Document | What |
|---|---|
| [plan_sprite_budget_fourth_colour.md](plans/plan_sprite_budget_fourth_colour.md) | a dynamic sprite budget and a fourth actor colour |
| [plan_shadow_palette.md](plans/plan_shadow_palette.md) | `roomOps` palette flashes |
| [design_palette_fades.md](plans/design_palette_fades.md) | palette fades and tints (parked) |
| [plan_object_actor_dir.md](plans/plan_object_actor_dir.md) | actor facing at objects and room entry |
| [plan_slotless_walk_to.md](plans/plan_slotless_walk_to.md) | walks for actors without a sprite slot |
| [plan_stop_walk_zero_walk.md](plans/plan_stop_walk_zero_walk.md) | stops that hold, zero-length walks |
| [plan_loading_snail.md](plans/plan_loading_snail.md) | the loading cursor |

## Archive (`archive/`)

Design notes for features that have shipped (or experiments that were closed), kept because no other doc
describes them in full.

| Document | What |
|---|---|
| [plan_verb_labels.md](archive/plan_verb_labels.md) | text-verb labels drawn from the game's own verb table |
| [plan_ui_prop_font.md](archive/plan_ui_prop_font.md) | the proportional panel font |
| [plan_text_position.md](archive/plan_text_position.md) | where message text is placed on screen |
| [plan_message_templates.md](archive/plan_message_templates.md) | message templates and string escapes |
| [plan_planted_chore_sequences.md](archive/plan_planted_chore_sequences.md) | planted animations: chore sequences baked into backgrounds |
| [plan_sid_audio.md](archive/plan_sid_audio.md) | the SID sound driver and stream formats |
| [plan_format_b.md](archive/plan_format_b.md) | Format B, the music stream encoding |
| [objmodel_id_space_hazards.md](archive/objmodel_id_space_hazards.md) | object-id space rules |
| [plan_deterministic_boot.md](archive/plan_deterministic_boot.md) | deterministic boot, for exact replays |
| [plan_mi2_boot_slice.md](archive/plan_mi2_boot_slice.md) | Monkey Island 2: from the original files to Scabb Island |
| [plan_multigame_roadmap.md](archive/plan_multigame_roadmap.md) | the multi-game roadmap |
| [plan_save_load_and_cart_handoff.md](archive/plan_save_load_and_cart_handoff.md) | save/load and the cart-to-cart hand-off |
| [plan_vanilla_and_recipes.md](archive/plan_vanilla_and_recipes.md) | vanilla builds, recipes and reproducibility |
| [plan_pal_ntsc_support.md](archive/plan_pal_ntsc_support.md) | PAL/NTSC support |
| [plan_vsp_scroll.md](archive/plan_vsp_scroll.md) | VSP scrolling (closed 2026-11-09; the code was removed 2026-12-17) |
| [plan_direct_view_decompress.md](archive/plan_direct_view_decompress.md) | decompressing views straight from ROM |
| [plan_highram_reclaim.md](archive/plan_highram_reclaim.md) | reclaiming `$E000–$FFFF` |
| [plan_vm_high_locals.md](archive/plan_vm_high_locals.md) | SCUMM `Local[7..15]` in the VM |
| [bug_stale_arg_globals.md](archive/bug_stale_arg_globals.md) | open: stale argument globals on under-passed `startScript` |
| [design_runtime_limb_compositor.md](archive/design_runtime_limb_compositor.md) | multi-cell sprite actors |
| [plan_lights.md](archive/plan_lights.md) | dark rooms and the flashlight |
| [plan_sky_and_palette_fixes.md](archive/plan_sky_and_palette_fixes.md) | sky colours and `RoomColor` |
