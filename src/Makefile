# SCUMM64 Game Build - cc65 EasyFlash CRT version
# Game code spread across Banks 0 and 3
# View data in Banks 1 and 2

CL65 = cl65
CA65 = ca65
LD65 = ld65

# Include paths for all subdirectories
INCLUDES = -I game -I gfx -I rom -I util -I vm --asm-include-dir game --asm-include-dir vm

# --- One-shot VM opcode trace ring (DEBUG) ---------------------------------
# `make VMTRACE=1` compiles vm/vm_trace.s into Bank 17, hooks both dispatch
# loops in vm/vm_slot_helpers.s, and arms the ring from game_change_room.s at
# every room entry.  Dump it with tools/emulator/dump_vm_trace.py.  Off by default:
# without VMTRACE the hook and the file both assemble to nothing, so the
# shipping build pays neither bytes nor cycles.  See vm/vmtrace.inc.
ifeq ($(VMTRACE),1)
VMTRACE_DEF = --asm-define VMTRACE
VMTRACE_SRC = vm/vm_trace.s
endif

# --- Per-opcode VICE trace stores (DEBUG) ----------------------------------
# `make OPTRACE=1` restores the slot/script/opcode stores to $3F83/$3F84/$3F87
# that tools/emulator/trace_opcodes.mon watches.  Off by default since 2026-09-18: they
# ran unconditionally on EVERY opcode (~20 cycles + 17 bytes of a bank that is
# full) for a monitor script nobody has attached in a shipping run.
ifeq ($(OPTRACE),1)
OPTRACE_DEF = --asm-define OPTRACE
endif

# --- Per-slot service counters (DEBUG) -------------------------------------
# `make SLOTPROF=1` adds a 4-byte hook to vm_run_one_slot that bumps a u8
# counter per slot at $1FD0-$1FDF.  It is what makes a STARVED slot visible:
# STATE and the saved PC read the same for a starved slot and a healthy
# poller, so without a service count a scheduler regression looks like a
# speed-up (handoff §1).  Read it with `tools/perf/perf_fps_sampler.py verify`.
# Independent of VMTRACE/ORPHANTRACE - different region, no shared state.
ifeq ($(SLOTPROF),1)
SLOTPROF_DEF = --asm-define SLOTPROF
endif

# Same stamp trick as VMTRACE: toggling the flag changes only the command
# line, which make does not track, so the state lives in the stamp's NAME.
SLOTPROF_STAMP = .slotprof_$(if $(filter 1,$(SLOTPROF)),on,off)
$(SLOTPROF_STAMP):
	@rm -f .slotprof_on .slotprof_off
	@touch $@

# --- Orphan-slot lifecycle ring (DEBUG) ------------------------------------
# `make ORPHANTRACE=1` compiles vm/orphan_trace.s into Bank 17 and
# game/orphan_trace_main.s into MAIN, hooks slot allocation / both stop paths
# / the per-frame id cleanup, and arms the ring from game_change_room.s at
# every room entry.  Dump it with tools/emulator/dump_orphan_trace.py.  It exists to
# identify what creates the unkillable id=0 slots in room 77 -- see
# vm/orphantrace.inc.
#
# It shares the $F400-$F7FF ring and the $DFEF pointer with VMTRACE, so the
# two are mutually exclusive.  Caught here rather than only at assembly time
# so the message names the flags rather than a .error inside an .include.
ifeq ($(ORPHANTRACE),1)
ifeq ($(VMTRACE),1)
$(error VMTRACE=1 and ORPHANTRACE=1 share the $$F400 ring and $$DFEF - pick one)
endif
# cc65 needs BOTH: --asm-define for the .s files, -D for the #ifdef in game.c.
ORPHANTRACE_DEF = --asm-define ORPHANTRACE -DORPHANTRACE
# (no Bank-17 source: the emitter lives in MAIN; Bank 17 only gets hooks)
ORPHANTRACE_MAIN_SRC = game/orphan_trace_main.s
endif

# Same stamp trick as VMTRACE: make does not track command lines, so the
# state has to live in the stamp's NAME or `make ORPHANTRACE=1` after a
# normal build silently keeps the uninstrumented binaries.
ORPHANTRACE_STAMP = .orphantrace_$(if $(filter 1,$(ORPHANTRACE)),on,off)
$(ORPHANTRACE_STAMP):
	@rm -f .orphantrace_on .orphantrace_off
	@touch $@

# --- Deterministic RNG for replay (DEBUG) ----------------------------------
# `make DEBUG_RNG=1` swaps OP_RAND/OP_RAND_V's 16-bit LCG for a 1-byte
# xorshift8 whose state lives in EasyFlash cart RAM at $DFEF instead of the
# shared VM scratch at $CF56/$CF57.
#
# WHY: $CF56/$CF57 are transient scratch for OP_STA_INDEXED (vm_fetch.s:2087),
# the string loader (LOADSTR_IDX), the variable-indexed bit ops
# (BITV_BIT_MASK) and the putActor queue (PUTACT_ACTOR).  Those uses are safe
# against each other -- none of them needs the bytes to survive its own opcode
# -- but the PRNG does, so the shipping "LCG" is really a hash of whatever the
# engine last did, and it silently re-seeds to $A5C3 whenever both bytes
# happen to land on zero.  That turns a one-frame timing difference into a
# different branch, which is what desynchronises a tools/emulator/replay_play.py run.
#
# The xorshift8 triple (1,1,2) is full-period (255) and never produces 0, so
# the seed-if-zero test can only ever fire once -- there is no mid-run
# re-seed.  Only the low byte was ever consumed (the modulo reads $CF56
# alone), so one byte of state loses nothing.
#
# Off by default: the aliasing does not hurt gameplay, and the shipping cart
# pays neither bytes nor cycles.  $DFEF is the one free byte of cart RAM
# (romcall.h:914, romcall_asm.s:568) and VMTRACE / ORPHANTRACE claim it as
# their ring index, so all three are mutually exclusive.
ifeq ($(DEBUG_RNG),1)
ifeq ($(VMTRACE),1)
$(error VMTRACE=1 and DEBUG_RNG=1 both claim $$DFEF - pick one)
endif
ifeq ($(ORPHANTRACE),1)
$(error ORPHANTRACE=1 and DEBUG_RNG=1 both claim $$DFEF - pick one)
endif
# cc65 needs BOTH: --asm-define for the .s files, -D for the #ifdef in vm_rom.c.
DEBUG_RNG_DEF = --asm-define DEBUG_RNG -DDEBUG_RNG
endif

# Same stamp trick as VMTRACE: the flag changes only the command line.
DEBUG_RNG_STAMP = .debug_rng_$(if $(filter 1,$(DEBUG_RNG)),on,off)
$(DEBUG_RNG_STAMP):
	@rm -f .debug_rng_on .debug_rng_off
	@touch $@

# --- Replay step-gate (DEBUG) ----------------------------------------------
# `make DEBUG_STEP=1` lets tools/emulator/replay_play.py FREEZE the game between
# events instead of letting it idle while the replayer thinks.
#
# WHY: replay is state-gated over a monitor socket with ~0.15 s polls, so the
# number of frames the game idles between two events is never the same twice.
# Idle frames are not inert -- ambient scripts keep drawing getRandomNr (a
# parked ego's VM is largely a poll loop), so a script that branches on a
# random value can take a different branch on replay than it did on record.
# DEBUG_RNG removes the shared-scratch amplifier; this removes the drift
# itself, by taking the socket out of the game's timeline: the engine parks
# ITSELF once the previous event has settled, and the replayer's thinking
# time happens entirely inside a frozen machine.
#
# Costs ~4 bytes of MAIN: since 2026-10-15 the gate body is a HICODE function
# (game.c dbg_step_frame) and only its call sits in the main loop -- it was
# 74 B of MAIN inline, and Loom's MAIN had 41 B.
# HICODE pays instead, and a DEBUG_STEP build without a trace ring
# links HITAIL at full size (HITAIL_CAP below), so release HITAIL is untouched.
# Composable with DEBUG_RNG: different state, and a reproducible replay
# generally wants both.
#
# With ORPHANTRACE (or VMTRACE) on, the ring owns $F400-$F7FF, HITAIL stays
# 5 KB, and the gate's HICODE competes with release code there -- Loom does
# not fit that way; MI1 may.
ifeq ($(DEBUG_STEP),1)
DEBUG_STEP_DEF = -DDEBUG_STEP --asm-define DEBUG_STEP
endif

# HITAIL size (c64_4000.cfg __HITAIL_CAP__): 6.5 KB ($E000-$F9FF), or 6 KB
# when a trace ring (VMTRACE / ORPHANTRACE) owns $F800-$F9FF.  (6 KB / 5.5 KB
# until 2026-10-30, when the per-actor block and HIRAM slid up 2 pages.)
# The first 6 KB load from bank 0 ROMH (boot0.s); anything above $F7FF loads
# from bank 4 ROML via util/hitail_tail.s, because bank 0 ROMH $1800-$1AFF
# is the EasyFlash EAPI slot (build_crt.py HITAIL_HEAD / HITAIL_TAIL_*).  The step
# gate's code lives in HICODE too (debug-only, so it never competes with
# release code for MAIN): release must leave it ~0.4 KB.  Release was 5 KB
# until 2026-10-28, when the ring shrank to 64 records so MAIN code
# (game/lc_draw.s) could move up.
HITAIL_CAP = 0x1A00
ifeq ($(VMTRACE),1)
HITAIL_CAP = 0x1800
endif
ifeq ($(ORPHANTRACE),1)
HITAIL_CAP = 0x1800
endif
HITAIL_LDDEF = -Wl -D,__HITAIL_CAP__=$(HITAIL_CAP) -Wl -D,__HIRAM_CAP__=$(GAME_HIRAM_SIZE)

DEBUG_STEP_STAMP = .debug_step_$(if $(filter 1,$(DEBUG_STEP)),on,off)
$(DEBUG_STEP_STAMP):
	@rm -f .debug_step_on .debug_step_off
	@touch $@

# Flipping VMTRACE changes only the command line, and make does not track
# command lines -- so encode the state in the stamp's NAME.  Toggling makes
# the expected stamp vanish, which rebuilds the VM bank and MAIN; leaving it
# alone leaves the stamp in place and rebuilds nothing.  Without this,
# `make VMTRACE=1` straight after a normal build silently keeps the
# uninstrumented binaries and you debug the wrong artifact.
VMTRACE_STAMP = .vmtrace_$(if $(filter 1,$(VMTRACE)),on,off)
$(VMTRACE_STAMP):
	@rm -f .vmtrace_on .vmtrace_off
	@touch $@

# Compiler flags for the game (custom config for code at $4000)
CFLAGS = --config c64_4000.cfg -O $(INCLUDES) $(VMTRACE_DEF) $(OPTRACE_DEF) $(ORPHANTRACE_DEF) $(DEBUG_STEP_DEF)

# Source files by directory
# ui_core.c = engine-generic UI; pers/$(UI_PERSONALITY)/ui_pers.c = the
# game personality module (link-time seam; see game/ui_personality.h).
# UI_PERSONALITY comes from the generated game/game_limits.mk (game.json
# "ui_personality"). GNU make regenerates a missing/stale included makefile
# via the $(GAME_LIMITS) rule below and restarts; the $(GAME_PRG) recipe
# guards against an empty value so there is no silent fallback.
# A plain `include`: with `-include` a FAILED regeneration (e.g. no
# patches.json) was ignored and make went on with an empty UI_PERSONALITY,
# reporting only "No rule to make game/pers//ui_pers.c"
# (docs/archive/plan_vanilla_and_recipes.md G3).  Goals that do not build anything
# keep the lenient form, so `make clean` works in a broken tree.
NO_LIMITS_GOALS = clean clean-all clean-rooms unpack derived check-prereqs
ifneq ($(MAKECMDGOALS),)
ifeq ($(filter-out $(NO_LIMITS_GOALS),$(MAKECMDGOALS)),)
LENIENT_LIMITS = 1
endif
endif
ifdef LENIENT_LIMITS
-include game/game_limits.mk
else
include game/game_limits.mk
endif
GAME_C = game/game.c game/ui_core.c game/pers/$(UI_PERSONALITY)/ui_pers.c game/objects.c game/dialogue.c game/pause_menu.c
GFX_C = gfx/bmptext.c
ROM_C = rom/romcall.c
C_SRCS = $(GAME_C) $(GFX_C) $(ROM_C)

# Assembly sources (fast blit routines, ROM-call infrastructure, VM helpers).
# Note: util/dzx0.s is NOT in MAIN — zx0_decompress moved into the Bank 18
# room-load module along with load_view (the only caller).
# Note: game/bundle_copier.s is NOT in MAIN either — it followed its only
# caller (load_room_bundle's body) into the Bank 18 room-load module
# (Phase C).
# Note: util/fastcopy.s is gone — its MAIN copy was dropped
# (zero importers) and its Bank 4 copy went with the dead BmpActor
# subsystem.
ASM_SRCS = $(ORPHANTRACE_MAIN_SRC) game/main_loop.s game/npc_walk.s game/npc_sprites.s game/ego_sprite.s game/objstore.s util/boot0.s util/hitail_tail.s util/crt0.s vm/vm_main_state.s game/memfill.s game/verb_dispatch.s game/obj_class.s rom/romcall_asm.s game/vm_queries.s game/drain_putact.s game/game_change_room.s game/sprite_rom.s gfx/objimg_draw.s game/ui_pad_line.s rom/get_object_name.s game/resolve_getdist_pos.s game/face_actor.s game/obj_get_at.s game/fs_hover.s game/name_override.s game/verb_labels.s game/obj_state_val.s game/pers/$(UI_PERSONALITY)/ui_click.s game/pers/$(UI_PERSONALITY)/ui_sentence.s game/ui_verbimg.s game/move_clamp_cursor.s game/facing_delta.s game/npc_masks.s game/load_wide_mask.s game/npc_dy.s game/npc_box.s game/actor_pos.s game/ego_bind.s game/coord_xform.s gfx/bmptext_save_region.s gfx/bmptext_timer.s game/dlg_bg.s game/saveload.s game/pause_f5.s game/dlg_petscii.s game/room_msg.s game/cam_gate.s game/objimg_dirty.s game/lights.s game/objbits.s game/actor_scale.s game/frame_clock.s game/dbg_keys.s game/dlg_cmd.s game/input_menu.s game/handle_input.s game/setobjname.s game/vm_msg_tick.s $(if $(filter 1,$(DEBUG_STEP)),game/dbg_step.s,) snd/snd_irq.s $(if $(filter 1,$(GAME_LIMB_COMP)),game/lc_draw.s,) $(if $(filter 1,$(GAME_XNPC)),game/npc_extra.s,)

# The generated per-room bundle rules below are defined before the `all:`
# target, so without this make would treat the first generated rule as the
# default goal and a bare `make` would just check that one bundle.
.DEFAULT_GOAL := all

# --- Game selection ---
# GAME picks the data/<game-id>/ namespace; CART picks a cart from that
# game's game.json. SCUMM64_GAME is exported so every python tool resolves the
# same game through tools/lib/game_paths.py.
GAME ?= mi1-ega
CART ?=
GAME_DATA = ../data/$(GAME)
# A cart build without CART= builds the game's default cart: game.json
# "default_cart", else its first cart.  Without this the output was named
# cart1.crt while the tools, given no --cart, packed the FIRST cart (Loom's
# and Zak's room viewer, MI2's part1, Indy 4's boot cart).  Only the cart
# build itself (`make`, `make all`) gets the default: `make global-scripts`
# and `make derived` keep building the whole-game data.
ifeq ($(strip $(CART)),)
ifeq ($(filter-out all,$(or $(MAKECMDGOALS),all)),)
CART := $(shell python3 -c "import json; g=json.load(open('$(GAME_DATA)/game.json')); print(g.get('default_cart') or ((g.get('carts') or [{}])[0].get('id') or ''))")
endif
endif
# Recipe stack (docs/archive/plan_vanilla_and_recipes.md M6): RECIPES names the
# recipes under data/<game>/recipes/, lowest first (default "reference");
# VANILLA=1 builds with none; WITHOUT drops curation items by slug
# (e.g. WITHOUT=room25-cannibals).  Each defaults to its SCUMM64_* (or legacy MI64_*) environment
# variable and is exported for the tools (GamePaths.recipe_dirs / recipe_file).
VANILLA ?= $(or $(SCUMM64_VANILLA),$(MI64_VANILLA))
RECIPES ?= $(or $(SCUMM64_RECIPES),$(MI64_RECIPES),reference)
WITHOUT ?= $(or $(SCUMM64_WITHOUT),$(MI64_WITHOUT))
override VANILLA := $(if $(filter 1,$(VANILLA)),1,0)
export SCUMM64_VANILLA := $(VANILLA)
export SCUMM64_RECIPES := $(RECIPES)
export SCUMM64_WITHOUT := $(WITHOUT)
# The input unpacked/ was made from (unpack_report.json "input_id", plan M8),
# when the unpacker recorded one: the derived data belongs to it too.
INPUT_ID := $(shell sed -n 's/.*"input_id": "\([^"]*\)".*/\1/p' $(GAME_DATA)/unpacked/unpack_report.json 2>/dev/null)
RECIPE_STACK = VANILLA=$(VANILLA) RECIPES=$(strip $(RECIPES)) WITHOUT=$(strip $(WITHOUT))$(if $(INPUT_ID), INPUT=$(INPUT_ID))
RECIPE_DIRS = $(if $(filter 1,$(VANILLA)),,$(wildcard $(addprefix $(GAME_DATA)/recipes/,$(RECIPES))))
# The topmost recipe's copy of a recipe file (GamePaths.recipe_file), or empty.
recipe_file = $(lastword $(wildcard $(addsuffix /$(1),$(RECIPE_DIRS))))
# make derived records the stack it built the derived data for; building
# carts for another stack from it would mix curations silently.
DERIVED_STACK := $(shell cat $(GAME_DATA)/.derived_stack 2>/dev/null)
ifneq ($(DERIVED_STACK),)
ifneq ($(DERIVED_STACK),$(RECIPE_STACK))
ifeq ($(filter derived unpack clean clean-all check-prereqs,$(MAKECMDGOALS)),)
$(error derived data in $(GAME_DATA) was built for "$(DERIVED_STACK)", this build is "$(RECIPE_STACK)": run make $(RECIPE_STACK) derived first)
endif
endif
endif
# The game's manifest: the port profile plus every recipe overlay
# (data/<game>/recipes/*/game.json, merged by GamePaths.manifest(); a vanilla
# build, SCUMM64_VANILLA=1, skips the overlays).  Rules depend on all of them.
GAME_MANIFEST = $(GAME_DATA)/game.json $(wildcard $(addsuffix /game.json,$(RECIPE_DIRS)))
# Limb compositor banks (rule below, near the orphan scripts).  Defined up
# here because rule prerequisites expand when make reads the rule.
LIMB_COMP_DECL = $(call recipe_file,limb_compositor.json)
# Optional per-game inputs (recipe files a vanilla build lacks).  A plain
# $(wildcard) dependency sees a file APPEAR but not DISAPPEAR, so deleting one
# left game_limits / snd_parts / the scripts stale (docs/archive/plan_vanilla_and_recipes.md
# M1).  OPT_INPUTS_LIST names which exist; it is rewritten only when that set
# changes, and the targets that read optional inputs depend on it.
# The recipe stack is written in too, so switching it rebuilds the same targets.
OPT_INPUTS = global_map.json prep_overlay.json sid/sfx/sfx_manifest.json
OPT_RECIPE_INPUTS = limb_compositor.json music_curation.json music_downmix.json ui_font_glyphs.txt label_font_glyphs.txt sprite_retouch.json
OPT_INPUTS_LIST = .optional_inputs.$(GAME)
$(OPT_INPUTS_LIST): FORCE
	@{ echo "stack $(RECIPE_STACK)"; \
	   (cd $(GAME_DATA) && ls -1 $(OPT_INPUTS) 2>/dev/null); \
	   for f in $(foreach f,$(OPT_RECIPE_INPUTS),$(call recipe_file,$(f))); do echo $$f; done; } > $@.tmp; \
	 cmp -s $@.tmp $@ || mv $@.tmp $@; rm -f $@.tmp
FORCE:
.PHONY: FORCE
LIMB_COMP = $(if $(LIMB_COMP_DECL),$(GAME_DATA)/limb_compositor/manifest.json,)
export SCUMM64_GAME := $(GAME)
# CART_ARG passes --cart to every object-id-consuming generator so each cart
# resolves object_defs.json's per-cart id-space (3c). SCUMM64_CART is exported for
# tools that read the active cart from the environment (build_room.load_id_map,
# which has no CLI). Both empty when CART is unset -> whole-game/base ids.
CART_ARG = $(if $(CART),--cart $(CART),)
export SCUMM64_CART := $(CART)

# Output files
GAME_PRG = game_cc65.prg
STARTUP_O = util/ef_startup_cc65.o
# Cart builds to build/<game>/<cart>.crt at the repo root; src/scumm64game.crt
# stays as a transition alias (symlink) so VICE launch lines keep working.
CART_NAME = $(if $(CART),$(CART),cart1)
# Defined here, above every rule that lists it: make expands a rule's
# prerequisites as it reads the line, so the GAME_LIMITS and OBJ_TABLE rules,
# which come before the stamp's own rule, used to see it EMPTY.  Switching
# GAME then kept the other game's game_limits.* (a Loom cart linked MI1's UI
# personality).  See the stamp rule below for what it does.
# Keyed on CART, not CART_NAME: a goal without CART= (make derived) generates
# game_limits.* for the first cart, and sharing the cart1 stamp kept those for
# a later `make` of the default cart (Loom: viewer's OG bank in cart1).
CART_STAMP = .cart_stamp_$(GAME)_$(or $(CART),none)
# The cart's orphan object-script bundle (rule further down).  Defined up here
# for the same reason: the room table lists it as a prerequisite, and defined
# at its rule it expanded EMPTY there, so a cart that does not prune its
# global scripts (MI1 cart 3) never built its bundle in a fresh tree and
# shipped without its 60 orphan handlers (found by the M5/M6 rebuild checks).
ORPHAN_DIR = $(GAME_DATA)/orphan/$(CART_NAME)
ORPHAN_BUNDLE = $(ORPHAN_DIR)/orphan.bundle
TARGET = ../build/$(GAME)/$(CART_NAME).crt
TARGET_ALIAS = scumm64game.crt

# Startup code outputs
STARTUP_ROML = ef_roml.bin
STARTUP_ROMH = ef_romh.bin

# ROM module outputs
ACTOR_ROM = bmpactor_rom.bin
SCROLL_ROM = scroll_rom.bin
VM_ROM = vm_rom.bin
BMPTEXT_ROM = bmptext_rom.bin
LC_ROM = lc_bank.bin
SND_ROM = snd_rom.bin

# SID music driver (bank 3 ROML $8100-$87FF) +
# the M2 sound table/streams: gen_snd_tracks.py converts every track in the
# manifest (py65 capture, per-.sid sidecars), packs the streams into the
# manifest's cart regions (chained with $80 bank page JUMP records) and
# emits snd/snd_table.inc (id->track table, assembled into the driver) +
# snd/snd_parts.json (+ snd/parts/*.bin) which build_crt.py places.  The
# output is PER CART (--cart: a track ships on the carts that pack its home
# room; an "audio": false cart gets an empty table) and per game, so these
# three outputs are build artifacts (.gitignore), regenerated on every
# GAME/CART switch through CART_STAMP.
SND_TRACKS_MANIFEST = $(GAME_DATA)/sid/tracks.json

# --- Room asset build ---
ROOM_DIR = $(GAME_DATA)/rooms
TOOLS_DIR = ../tools

BUILD_ROOM = $(TOOLS_DIR)/build/build_room.py

# Every subdir matching data/rooms/room_*/ is a room; its bundle lives at
# <dir>/<dir_basename>.bundle. The generated rule below makes each bundle
# depend on every JSON/PNG file in its directory plus build_room.py, so a
# `make` after `tools/build/regenerate_scripts.sh <room>` (or any edit to
# walkboxes.json / objects.json / room.json / view.png / zplane.png) rebuilds
# the bundle. Must land next to the source dir because build_crt.py reads
# <src>/<src_basename>.bundle — using a separate output dir once produced a
# dead pipeline where `make` rebuilt bundles the CRT never loaded.
ROOM_DIRS := $(sort $(wildcard $(ROOM_DIR)/room_*))
ALL_ROOM_FILES := $(foreach d,$(ROOM_DIRS),$(d)/$(notdir $(d)).bundle)

# scripts.json regeneration: a stamp file tracks converter Python source
# mtimes. Touching any converter file (ls.py / util.py / oc.py / opcodes.py
# / convert_scripts.py / regenerate_scripts.sh / re/scumm_disasm.py) marks
# the stamp out-of-date; its recipe runs the full regenerate_scripts.sh
# sweep, which rewrites every covered scripts.json. The bundle rule's
# wildcard dep then picks up the new mtimes and rebuilds each room bundle.
# Rooms 059_stans / 063_map / 088_fighting have hand-authored scripts.json
# and are intentionally not in the script. Without this dep, converter
# changes would land but per-room bundles would silently keep using stale
# bytecode (the regression that motivated this rule).  build_global_scripts.py
# is a converter dep too: room scripts import its compute_prologue_arg_count
# to zero-fill the arg slots of the globals they call.
SCRIPTS_STAMP = $(ROOM_DIR)/.scripts_stamp
CONVERTER_DEPS = $(wildcard $(TOOLS_DIR)/convert/scumm2mi64/*.py) \
                 $(TOOLS_DIR)/convert/convert_scripts.py \
                 $(TOOLS_DIR)/build/build_global_scripts.py \
                 $(TOOLS_DIR)/convert/re/scumm_disasm.py \
                 $(TOOLS_DIR)/build/regenerate_scripts.sh \
                 $(GAME_DATA)/regenerate_scripts.sh \
                 $(TOOLS_DIR)/convert/regenerate_room_scripts.py \
                 $(wildcard $(GAME_DATA)/convert.json) \
                 $(wildcard $(GAME_DATA)/post_patches/*.py) \
                 $(wildcard $(GAME_DATA)/global_map.json) \
                 $(wildcard $(GAME_DATA)/patches.json) \
                 $(wildcard $(GAME_DATA)/recipes/*/source_patches.json)

# Opcode-map collision gate.  Fails the build before any script regen / VM
# build when an opcode is doubly-claimed (the road-49 0x6E/0x76 cursor-vs-
# putActor bug) or var-form-reachable (the 0x53/0x54 near-miss).  Stamp so it
# only runs when the opcode map changes.  See tools/checks/check_opcode_map.py.
OPCODE_OK = .opcode_map.ok
$(OPCODE_OK): $(TOOLS_DIR)/checks/check_opcode_map.py \
              $(TOOLS_DIR)/convert/scumm2mi64/opcodes.py \
              $(TOOLS_DIR)/convert/scumm2mi64/util.py \
              vm/vm_rom.c
	python3 $(TOOLS_DIR)/checks/check_opcode_map.py --root ..
	@touch $@

# EasyFlash bank-shadow gate: every store to $DE00/$DE02 in src/ (and the
# packer's loader blobs) must be in the audited inventory of
# tools/checks/check_bank_shadow.py, each under one of the rom/efshadow.inc
# rules; an unaudited writer can leave the music IRQ restoring the wrong
# bank.  Stamp so it only reruns when a source, the packer or the checker
# changes.  The cart depends on it.
BANK_SHADOW_OK = .bank_shadow.ok
BANK_SHADOW_SRCS := $(shell find . -name '*.s' -o -name '*.c' | grep -v -e node_modules -e '_gen\.c$$')
$(BANK_SHADOW_OK): $(TOOLS_DIR)/checks/check_bank_shadow.py \
                   $(TOOLS_DIR)/build/build_crt.py $(BANK_SHADOW_SRCS)
	python3 $(TOOLS_DIR)/checks/check_bank_shadow.py
	@touch $@

# Reader-parity gate: tools/convert/re/scumm_disasm.py must start every instruction
# where descumm does, for every script of the active game.  A wrong operand
# count desyncs the reader and the converter silently turns data bytes into
# opcodes (MI1's SC_009 shipped junk drawObject/walk ops that way until
# 2026-10-02).  Offset parity does not catch a right-length/wrong-meaning
# decode (0x70 lights vs isSoundRunning) — that needs a table review.
# Stamp per game so it only reruns when the reader changes.
READER_OK = .reader_parity.$(GAME).ok
$(READER_OK): $(TOOLS_DIR)/checks/check_reader_parity.py \
              $(TOOLS_DIR)/convert/re/scumm_disasm.py \
              $(TOOLS_DIR)/convert/scumm2mi64/script_scan.py
	python3 $(TOOLS_DIR)/checks/check_reader_parity.py --game $(GAME)
	@touch $@

check-reader:
	python3 $(TOOLS_DIR)/checks/check_reader_parity.py --game $(GAME) -v

# Order-only on the global-script blob: convert_scripts.py reads its index to
# tell global startScript targets from room-local ones, and without it every
# global startScript would be dropped (it now refuses to run instead;
# docs/archive/plan_vanilla_and_recipes.md G5).
$(SCRIPTS_STAMP): $(CONVERTER_DEPS) $(OPCODE_OK) $(READER_OK) $(PSEUDOROOMS_JSON) $(OPT_INPUTS_LIST) | $(GLOBAL_SCRIPTS_BIN)
	bash $(TOOLS_DIR)/build/regenerate_scripts.sh
	@touch $@

# Per-actor object identity / name / classes.  build_room.py folds each room's
# rows into its bundle (actor->object table + name table), so a bundle is stale
# the moment this file changes — it is NOT matched by the room dir's own
# *.json wildcard.  Defined here rather than next to $(CLASS_TABLE) because
# $(eval) below expands it immediately.
ACTOR_OBJ_MAP = $(GAME_DATA)/actor_obj_map.json

define ROOM_BUNDLE_RULE
$(1)/$(notdir $(1)).bundle: $$(wildcard $(1)/*.json) $$(wildcard $(1)/*.png) $$(BUILD_ROOM) $$(SCRIPTS_STAMP) $$(ACTOR_OBJ_MAP) $$(wildcard $$(GAME_DATA)/position_targets.json) $$(call recipe_file,assets/rooms/$(notdir $(1))/view.png) $$(call recipe_file,actor_obj_map.json) $$(OPT_INPUTS_LIST)
	python3 $$(BUILD_ROOM) $(1) -o $$@
endef

$(foreach d,$(ROOM_DIRS),$(eval $(call ROOM_BUNDLE_RULE,$(d))))

# Per-cart outputs live under build/, not data/ (plan_vanilla_and_recipes.md
# M5): GamePaths.name_bank / class_table resolve the same paths.
CART_BUILD_DIR = ../build/$(GAME)/$(CART_NAME)
NAME_BANK = $(CART_BUILD_DIR)/name_bank.bin
CLASS_TABLE = $(CART_BUILD_DIR)/class_table.bin
OBJ_TABLE = game/obj_table_gen.c
OBJ_DEFS_JSON = $(GAME_DATA)/object_defs.json
DOBJ_XML = $(GAME_DATA)/unpacked/dobj.xml

# --- Global scripts (SCUMM SC_*.dmp → MI64 bytecode bank images) ---
# build_crt.py reads this file directly; without an explicit Make rule it
# can go stale silently after converter changes (which happened during the
# eval-stack-underflow investigation — fixed converter, but global_scripts.bin
# was 6 days old, so the bug-fixed bytecode never made it into the CRT).
# Cart-aware blob: the active cart's game.json entry may name its blob
# basename via "global_blob" (default global_scripts).  The cart-2
# continue-from-save builds declare "global_scripts_<cartN>boot" so their blob
# (with the SC_001 boot handshake, "when": "<cartN>_boot") is a DISTINCT file that coexists with
# cart-1's instead of thrashing it.  Data-driven — no cart ids in the
# Makefile; build_crt.py reads the same field.
GS_BLOB_BASE := $(shell python3 -c "import json; g=json.load(open('$(GAME_DATA)/game.json')); cs=g.get('carts') or [{}]; c=[x for x in cs if x.get('id')=='$(CART_NAME)']; print((c[0] if c else cs[0]).get('global_blob','global_scripts'))")
GS_BLOB_FLAG = --blob $(GS_BLOB_BASE)
GLOBAL_SCRIPTS_BIN = $(GAME_DATA)/global_scripts/$(GS_BLOB_BASE).bin
# Per-cart pruning (carts[].gscript_prune, a recipe knob: read through
# GamePaths.manifest(), which merges the recipe overlay): the cart packs only the
# global scripts its rooms can reach, repacked from the canonical blob by
# tools/build/prune_gscripts.py into build/<game>/<cart>.gscripts.bin.  The canonical
# blob stays whole (the room converter and the corpus audits read it).  Empty
# when the cart does not prune.
GS_PRUNE := $(shell python3 -c "import sys; sys.path.insert(0, '$(TOOLS_DIR)'); import toolpath; from game_paths import GamePaths; g=GamePaths('$(GAME)').manifest(raw=True); c=[x for x in g.get('carts') or [] if x.get('id')=='$(CART_NAME)']; print(1 if c and c[0].get('gscript_prune') else '')")
PRUNED_GSCRIPTS = $(if $(GS_PRUNE),../build/$(GAME)/$(CART_NAME).gscripts.bin,)
GLOBAL_SCRIPTS_SRCS = $(wildcard $(GAME_DATA)/unpacked/DISK*/LE/LF_*/SC_*.dmp)
# Games with limits.persist_union_carts: every other cart's blob, cart:blob
# pairs (aliases excluded); the rules are with the global-script rules below.
UNION_BLOBS := $(shell python3 -c "import sys; sys.path.insert(0, '$(TOOLS_DIR)'); import toolpath; from game_paths import GamePaths; m=GamePaths('$(GAME)').manifest(); l=m.get('limits', {}); al=(l.get('object_cart_plan') or {}).get('aliases', {}); seen={'$(GS_BLOB_BASE)'}; out=[]; [(seen.add(b), out.append(c['id']+':'+b)) for c in (m.get('carts') or []) if l.get('persist_union_carts') and c['id'] not in al for b in [c.get('global_blob', 'global_scripts')] if b not in seen]; print(' '.join(out))" 2>/dev/null)
UNION_BLOB_FILES = $(foreach p,$(UNION_BLOBS),$(GAME_DATA)/global_scripts/$(word 2,$(subst :, ,$(p))).bin)

# --- Pseudo-room (metaroom) alias map, derived from SC_001's pseudoRoom opcodes ---
# Must be built BEFORE any script conversion: known_room_ids() reads it so the
# forest's loadRoom(201..220) emits LDROOM instead of being dropped, and
# build_crt.py clones the host room_table entry per alias. See
# tools/unpack/extract_pseudorooms.py.
PSEUDOROOMS_JSON = $(GAME_DATA)/pseudorooms.json
PSEUDOROOMS_DEPS = $(TOOLS_DIR)/unpack/extract_pseudorooms.py \
                   $(TOOLS_DIR)/build/build_global_scripts.py \
                   $(TOOLS_DIR)/convert/re/scumm_disasm.py
# Runtime class-bit map (auto-allocated from a whole-.dmp scan; pins live in
# the per-game patch config MI1_PATCHES_JSON). build_global_scripts.py
# auto-detects it and injects the SC_001 boot seeds from it — listed as a
# real dep so allocator/pin edits rebuild the global scripts (cf. the
# OBJ_DEFS_JSON dep gap that shipped a stale T-shirt pickup).
CLASS_BIT_MAP_JSON = $(GAME_DATA)/class_bit_map.json
# Per-game patch config: class pins + global-script replacement bodies and
# NOP byte-patches. The tools stay game-agnostic; the game knowledge is here.
GAME_PATCHES_JSON = $(GAME_DATA)/patches.json
GLOBAL_SCRIPTS_DEPS = $(TOOLS_DIR)/build/build_global_scripts.py \
                      $(TOOLS_DIR)/convert/convert_scripts.py \
                      $(wildcard $(TOOLS_DIR)/convert/scumm2mi64/*.py) \
                      $(wildcard $(TOOLS_DIR)/convert/re/*.py) \
                      $(OBJ_DEFS_JSON) \
                      $(CLASS_BIT_MAP_JSON) \
                      $(GAME_PATCHES_JSON) \
                      $(wildcard $(GAME_DATA)/recipes/*/source_patches.json) \
                      $(GAME_MANIFEST)

ROOM_TABLE_INC = game/room_table_gen.inc

# Per-game limits header/equates, generated from game.json "limits"
# (single source of truth; replaces hand-synced EXT_SLOTS/PACKED_BIT_BASE).
GAME_LIMITS = game/game_limits.h game/game_limits.inc game/game_limits.mk
# box_matrix_rooms.json (GAME_BOXMATRIX_ROOMS) has its own rule below.
BOX_MATRIX_JSON = $(GAME_DATA)/box_matrix_rooms.json
# prep_overlay.json feeds the PREP_OVERLAY_* table; wildcard so a game
# converted without that pre-pass (no file) still generates (zero table,
# feature assembles away).
# Toolchain + game-file check, once per game (tools/build/check_prereqs.py): a fresh
# tree gets a list of what to install / extract instead of the first tool's
# stack trace.
PREREQ_OK = .prereqs.$(GAME).ok
ZX02_BIN = $(TOOLS_DIR)/third_party/zx02 $(TOOLS_DIR)/third_party/dzx02
$(PREREQ_OK): $(TOOLS_DIR)/build/check_prereqs.py $(ZX02_BIN)
	python3 $(TOOLS_DIR)/build/check_prereqs.py --game $(GAME) -q
	@touch $@

check-prereqs: $(ZX02_BIN)
	python3 $(TOOLS_DIR)/build/check_prereqs.py --game $(GAME)

# The ZX02 compressor, built from the vendored source on first use (any
# platform with a C compiler; tools/third_party/zx02_build/README.md).
$(ZX02_BIN) &: $(wildcard $(TOOLS_DIR)/third_party/zx02_src/*.c $(TOOLS_DIR)/third_party/zx02_src/*.h)
	bash $(TOOLS_DIR)/third_party/zx02_build/build.sh

# A game that seeds the persist overlay at boot (game.json
# limits.object_state_bits_boot) takes the seed slots from the persist
# allowlist, which the converted scripts decide: regenerate on a script change
# (build_crt.check_persist_boot_seeds fails the build if they still disagree).
# The scan reads the cart's global-script blob, and every cart's under
# limits.persist_union_carts: named as files (not a wildcard of the indexes
# that happen to exist), so a fresh tree builds them before the limits.
PERSIST_SEED_DEPS := $(if $(shell grep -l '"object_state_bits_boot": true' $(GAME_MANIFEST) 2>/dev/null),$(wildcard $(GAME_DATA)/rooms/*/scripts.json) $(GLOBAL_SCRIPTS_BIN) $(UNION_BLOB_FILES))

$(GAME_LIMITS) &: $(PERSIST_SEED_DEPS) $(PREREQ_OK) $(OPT_INPUTS_LIST) $(GAME_MANIFEST) c64_4000.cfg $(wildcard $(GAME_DATA)/prep_overlay.json $(GAME_DATA)/actor_config.json $(GAME_DATA)/patches.json) $(LIMB_COMP_DECL) $(GAME_DATA)/object_defs.json $(BOX_MATRIX_JSON) $(TOOLS_DIR)/build/gen_game_limits.py $(CART_STAMP)
	python3 $(TOOLS_DIR)/build/gen_game_limits.py --game $(GAME) $(CART_ARG)

all: $(TARGET)

# Step 0a: Generate object table from JSON (needs room table for room filter)
$(OBJ_TABLE): $(OBJ_DEFS_JSON) $(ROOM_TABLE_INC) $(CART_STAMP)
	python3 $(TOOLS_DIR)/build/build_obj_table.py $(OBJ_DEFS_JSON) -o $@ $(CART_ARG)

# Step 0b: Generate room_table from bin packing layout (no game binary needed)
# MUST regenerate when the active cart's room set changes: game.json is a real
# dep, and CART_STAMP forces a rebuild when `make CART=` selects a different
# cart (the stamp filename encodes game+cart). Without these, the table—and
# everything filtered by it (obj_table room filter)—lagged one build behind
# the cart config: the final build_crt.py run rewrote the .inc AFTER
# build_obj_table.py had already consumed the previous build's copy, so every
# first build after a room-set change shipped an engine whose object table
# dropped the newly added rooms' objects (entry-script SETSTATE on a missing
# object then wedged the room's entry — cart2min deck regression).
# Also: --gen-room-table previously ran with NO --cart, silently generating
# the FIRST cart's (cart1's) table regardless of CART.
$(CART_STAMP):
	@rm -f .cart_stamp_*
	@touch $@
# Depends on the global-script blob because build_crt validates every
# patches.json "global_script_adopt" hoist against the ACTIVE cart's blob
# index (_check_adopted_scripts): a room whose call sites were renumbered
# to an adopted global must not be packed on a cart whose blob lacks it.
$(ROOM_TABLE_INC): $(ALL_ROOM_FILES) $(TOOLS_DIR)/build/build_crt.py $(GAME_MANIFEST) $(CART_STAMP) $(ORPHAN_BUNDLE) $(GLOBAL_SCRIPTS_BIN) $(LIMB_COMP) $(PRUNED_GSCRIPTS) game/ui_font_cfg.inc
	python3 $(TOOLS_DIR)/build/build_crt.py --gen-room-table --game $(GAME) $(if $(CART),--cart $(CART),)

# Step 1: Build game PRG (RAM code)
# cc65 sp = $1B00 (C stack at $1A00-$1AFF, outside the cart-shadow window;
# see c64_4000.cfg) is set by util/crt0.s, the custom crt0
# that replaced cc65's stock one; the stock crt0 needed a
# post-link byte patch here (LDX #$C0 -> #$1B), retired with it.
$(GAME_PRG): $(C_SRCS) $(ASM_SRCS) vm/vm_local_tables.inc $(OBJ_TABLE) $(GAME_LIMITS) $(VMTRACE_STAMP) $(ORPHANTRACE_STAMP) $(DEBUG_STEP_STAMP)
	@test -n "$(strip $(UI_PERSONALITY))" || { echo "UI_PERSONALITY empty - game_limits.mk missing/stale (game.json ui_personality)"; exit 1; }
	@# Same-address alias gate: two #defines/equates claiming one byte fail
	@# the build (the $$CFFA PRINT_AT_ROW/LDROOM_PRESERVE_ACTORS collision
	@# class, 2026-06-12). Grandfathered debt: tools/checks/mem_alias_baseline.txt.
	@python3 $(TOOLS_DIR)/checks/check_mem_collisions.py --aliases-only
	$(CL65) $(CFLAGS) $(HITAIL_LDDEF) -m game.map -Ln game.lbl -o $@ $(C_SRCS) $(ASM_SRCS)

# Step 2: Build ROM modules (execute from ROM)
# rom_dispatch.s = pure asm dispatcher
# bmpactor_rom.c = room-bundle loader (bundle_load_impl)
# mask_sprite.s = sprite masking assembly routine
# gfx/scroll_speed.s = the coarse-shift bitmap speedcode (bank 8 reaches it
#   through the bank-hop stub in its RAM helper; the entry addresses go to
#   bank 8's build as game/scroll_speed_addr.inc, generated below).
# gfx/proptext.s (proportional panel text) rides
# in Bank 4; it assembles empty unless game.json names a "ui_font", and
# ui_font.inc is regenerated from that text font (or written empty).
UI_FONT_INC = game/ui_font.inc
UI_FONT_CFG = game/ui_font_cfg.inc
# A recipe's ui_font_glyphs.txt layers glyphs over the font below it
# (GamePaths.ui_font_path writes the merged font; refreshed here first).
UI_FONT_LAYERS = $(foreach d,$(RECIPE_DIRS),$(wildcard $(d)/ui_font_glyphs.txt))
$(UI_FONT_INC) $(UI_FONT_CFG) &: $(GAME_LIMITS) $(TOOLS_DIR)/graphics/gen_ui_font.py $(if $(GAME_UI_FONT_TXT),$(GAME_UI_FONT_TXT),) $(UI_FONT_LAYERS)
	$(if $(UI_FONT_LAYERS),cd $(TOOLS_DIR) && python3 -c 'import toolpath; from game_paths import GamePaths; GamePaths().ui_font_path()')
	python3 $(TOOLS_DIR)/graphics/gen_ui_font.py compile $(if $(GAME_UI_FONT_TXT),--font $(GAME_UI_FONT_TXT),) -o $(UI_FONT_INC) --cfg $(UI_FONT_CFG)

$(ACTOR_ROM) bmpactor_rom.lbl &: rom/rom_dispatch.s gfx/bmpactor_rom.c gfx/mask_sprite.s gfx/scroll_speed.s gfx/proptext.s $(UI_FONT_INC) $(UI_FONT_CFG) $(GAME_LIMITS) rom/romcall.h rom/romcode.cfg
	$(CL65) -t none -O $(INCLUDES) -m bmpactor_map.txt -Ln bmpactor_rom.lbl --config rom/romcode.cfg -o $(ACTOR_ROM) rom/rom_dispatch.s gfx/bmpactor_rom.c gfx/mask_sprite.s gfx/scroll_speed.s gfx/proptext.s

# bank 4 speedcode entry points for bank 8's bank-hop stub (gfx/scroll_rom.s)
game/scroll_speed_addr.inc: bmpactor_rom.lbl
	@awk '$$3 == "._scroll_speed_left" { print "SPEED_LEFT  = $$" substr($$2, 3) } $$3 == "._scroll_speed_right" { print "SPEED_RIGHT = $$" substr($$2, 3) }' $< > $@
	@test $$(wc -l < $@) -eq 2 || { echo "$@: speedcode entries missing from $<" >&2; rm -f $@; exit 1; }

# Step 2b: Build Scroll ROM module (Bank 8)
# scroll_dispatch.s = dispatcher for scroll+walkbox functions
# scroll_rom.s = coarse scroll implementations
# walkbox_asm.s = walkbox functions in pure assembly
$(SCROLL_ROM): game/scroll_speed_addr.inc gfx/scroll_dispatch.s gfx/scroll_rom.s gfx/walkbox_asm.s gfx/actor_speed.s gfx/scroll_cursor.s gfx/scrollcode.cfg gfx/walkbox.h rom/romcall.h $(GAME_LIMITS)
	$(CL65) -t none -O $(INCLUDES) -m scroll_map.txt --config gfx/scrollcode.cfg -o $@ gfx/scroll_dispatch.s gfx/scroll_rom.s gfx/walkbox_asm.s gfx/actor_speed.s gfx/scroll_cursor.s

# Step 2c: Build VM ROM module (Bank 17)
# vm_dispatch.s = dispatcher for VM functions
# vm_rom.c = VM interpreter implementations
# vm_fetch.s = assembly fetch routine for runtime script base
# vm_tick_phase1.s = assembly Phase 1 scheduler (delay/wait checks for 8 slots)
# vm_slot_helpers.s = assembly ACTIVE_SLOT dispatch helpers
# vm_getactor.s = arbitrated arm for the shared getActor* query mailbox
# -Oi (not plain -O): Bank 17 is a full 16KB and has no slack, and -Oi
#   inlines cc65's incax2/ldax0sp/... runtime helpers into constant-address
#   arithmetic.  Worth ~30 B of ROM here and nothing else changes; the
#   codegen diff vs -O is peephole-only.  Keep it on this rule alone --
#   the other banks are not tight and do not need re-verifying.
$(VM_ROM): vm/vm_dispatch.s vm/vm_rom.c vm/vm_fetch.s vm/vm_tick_phase1.s vm/vm_slot_helpers.s vm/vm_getactor.s vm/vm_cmpops.s vm/vm_local_tables.inc $(VMTRACE_SRC) vm/vmtrace.inc $(VMTRACE_STAMP) $(ORPHANTRACE_VM_SRC) vm/orphantrace.inc $(ORPHANTRACE_STAMP) vm/slotprof.inc $(SLOTPROF_STAMP) $(DEBUG_RNG_STAMP) vm/vmcode.cfg rom/romcall.h snd/snd_state.inc $(OPCODE_OK) $(GAME_LIMITS)
	$(CL65) -t none -Oi $(INCLUDES) --config vm/vmcode.cfg -m vm_rom_map.txt -Ln vm_rom.lbl $(VMTRACE_DEF) $(OPTRACE_DEF) $(ORPHANTRACE_DEF) $(SLOTPROF_DEF) $(DEBUG_RNG_DEF) -o $@ vm/vm_dispatch.s vm/vm_rom.c vm/vm_fetch.s vm/vm_tick_phase1.s vm/vm_slot_helpers.s vm/vm_getactor.s vm/vm_cmpops.s $(VMTRACE_SRC) $(ORPHANTRACE_VM_SRC)

# Step 2d: Build Bmptext ROM module (Bank 18 ROML, shared with room-load)
# bmptext_dispatch.s = dispatcher for bmptext + room-load functions
# bmptext_rom.c    = font data and text rendering implementations
# bmptext_font.s   = assembly helper for font pointer lookup
# roomload_rom.c   = load_view + load_room_bundle bodies + verb_table
#                    save/restore
# bundle_copier.s  = $0340 copier template installer (only caller is the
#                    load_room_bundle body above — moved out of MAIN with it)
# conv_rom.c       = conversation/dialogue subsystem relocated out of MAIN
#                    to free MAIN space
# conv_fetch_global.s = its global-script message fetch, hand-asm
# conv_drawobj.s   = OP_DRAW_OBJECT hit-box reposition body, relocated out of
#                    vm_rom (Bank 17); reached via CONV_FUNC_DRAW_OBJECT
# conv_untouch.s   = class-24 (untouchable) set/clear body for the OP_SETSTATE
#                    $FE/$FF sentinels; reached via CONV_FUNC_SET_UNTOUCH
# conv_persist.s   = persistent ext-state overlay (ids >= 58 allowlist):
#                    table + set/get/inject bodies in Bank-18 ROMH first 512 B
#                    (bmptextcode.cfg ROMH18 → bmptext_rom.bin grows to 8704 B;
#                    build_crt.py splits + patches the allowlist table)
$(BMPTEXT_ROM): gfx/bmptext_dispatch.s gfx/bmptext_rom.c gfx/bmptext_font.s gfx/seg_place.s gfx/mask_wide_rom.s game/roomload_rom.c game/bundle_copier.s game/conv_rom.c game/conv_fetch_global.s gfx/conv_drawobj.s gfx/conv_untouch.s gfx/conv_set_state.s gfx/conv_drawfamily.s gfx/conv_persist.s gfx/conv_class24.s vm/conv_vmops.c vm/conv_sound.s vm/conv_local_indexed.s vm/conv_actor_class.s vm/conv_actor_scale.s rom/objbits_rom.s snd/snd_state.inc util/dzx0.s gfx/bmptextcode.cfg rom/romcall.h $(GAME_LIMITS)
	$(CL65) -t none -O $(INCLUDES) -m bmptext_map.txt -Ln bmptext.lbl --config gfx/bmptextcode.cfg -o $@ gfx/bmptext_dispatch.s gfx/bmptext_rom.c gfx/bmptext_font.s gfx/seg_place.s gfx/mask_wide_rom.s game/roomload_rom.c game/bundle_copier.s game/conv_rom.c game/conv_fetch_global.s gfx/conv_drawobj.s gfx/conv_untouch.s gfx/conv_set_state.s gfx/conv_drawfamily.s gfx/conv_persist.s gfx/conv_class24.s vm/conv_vmops.c vm/conv_sound.s vm/conv_local_indexed.s vm/conv_actor_class.s vm/conv_actor_scale.s rom/objbits_rom.s util/dzx0.s

# Step 2e: Build SID driver module (Bank 3 ROML $8100-$87FF) + sound table
# snd_rom.s      = tick/pump/start-stop dispatch; includes the SHARED
#                  stream core (sid_stream_core.s) the M0 host round-trip
#                  verified register-exact, and the generated sound table
# snd_table.inc / snd_parts.json = gen_snd_tracks.py output (see above)
snd/snd_table.inc snd/snd_mod.inc: snd/snd_parts.json
	@true
snd/snd_parts.json: $(SND_TRACKS_MANIFEST) $(OPT_INPUTS_LIST) $(CART_STAMP) $(GAME_MANIFEST) $(call recipe_file,music_curation.json) $(call recipe_file,music_downmix.json) $(wildcard $(GAME_DATA)/sid/sfx/*.sfxmini) $(wildcard $(GAME_DATA)/sid/sfx/sfx_manifest.json) $(TOOLS_DIR)/audio/gen_snd_tracks.py $(TOOLS_DIR)/audio/music_curation.py $(TOOLS_DIR)/audio/formatb.py $(TOOLS_DIR)/audio/adlib_pitch.py $(TOOLS_DIR)/audio/adlib_envelope.py $(TOOLS_DIR)/audio/map_adlib_to_sid.py $(TOOLS_DIR)/audio/downmix_to_sid_voices.py $(TOOLS_DIR)/audio/formatc.py $(TOOLS_DIR)/audio/imuse_ir.py $(TOOLS_DIR)/audio/sid_release.py $(TOOLS_DIR)/audio/generate_sid_tune.py $(TOOLS_DIR)/audio/imuse_player/smf.py $(TOOLS_DIR)/audio/imuse_player/adlib_driver.py
	python3 $(TOOLS_DIR)/audio/gen_snd_tracks.py $(SND_TRACKS_MANIFEST) --out-dir snd $(CART_ARG)

# A cart with "audio": "imuse" builds the Format C player into the driver, with a larger
# window (sndrom_fmtc.cfg).  Every other cart's driver stays what it was.
SND_IMUSE := $(shell python3 -c "import json; g=json.load(open('$(GAME_DATA)/game.json')); cs=g.get('carts') or [{}]; c=[x for x in cs if x.get('id')=='$(CART_NAME)']; print(1 if (c[0] if c else cs[0]).get('audio')=='imuse' else '')")
SND_FLAGS = $(if $(SND_IMUSE),--asm-define FMTC=1 --config snd/sndrom_fmtc.cfg,--config snd/sndrom.cfg)

$(SND_ROM): $(GAME_MANIFEST) snd/snd_rom.s snd/sid_stream_core.s snd/fmtb_core.s snd/fmtc_core.s snd/fmtc_state.inc snd/fmtb_freq.inc snd/snd_state.inc snd/sndrom.cfg snd/sndrom_fmtc.cfg snd/snd_table.inc snd/snd_mod.inc
	$(CL65) -t none -m snd_map.txt $(SND_FLAGS) -o $@ snd/snd_rom.s

# Step 3: Assemble startup code
$(STARTUP_O): util/ef_startup_cc65.s
	$(CA65) -t c64 -o $@ $<

# Step 4: Link startup to create ROM bank files
$(STARTUP_ROML) $(STARTUP_ROMH): $(STARTUP_O) util/ef_startup.cfg
	$(LD65) -C util/ef_startup.cfg $<

# --- Room table (generated by build_crt.py, embedded in name bank) ---
ROOM_TABLE_BIN = game/room_table.bin

$(ROOM_TABLE_BIN): $(TOOLS_DIR)/build/build_crt.py $(GAME_MANIFEST) $(CART_STAMP) $(PRUNED_GSCRIPTS)
	python3 $(TOOLS_DIR)/build/build_crt.py --gen-room-table --game $(GAME) $(if $(CART),--cart $(CART),)

# --- Name bank ---
NAME_BANK_DEPS = $(wildcard $(ROOM_DIR)/room_*/objects.json) $(wildcard $(ROOM_DIR)/room_*/scripts.json) $(wildcard $(ROOM_DIR)/room_*/*.bundle) $(GAME_DATA)/patches.json $(TOOLS_DIR)/build/build_name_bank.py

$(CLASS_TABLE): $(DOBJ_XML) $(OBJ_DEFS_JSON) $(ACTOR_OBJ_MAP) $(TOOLS_DIR)/build/build_class_table.py $(CART_STAMP)
	@mkdir -p $(@D)
	python3 $(TOOLS_DIR)/build/build_class_table.py $(DOBJ_XML) --obj-defs $(OBJ_DEFS_JSON) --actor-obj-map $(ACTOR_OBJ_MAP) -o $@ $(CART_ARG)
	# Note: the old --set-class 637:5 band-aid was removed. It papered
	# over a global off-by-one in dobj.xml extraction (obj 637 reads its real
	# class 5 natively once build_class_table.py applies the id-1 correction).

# Static gate: any object that scripts.json gives a verb-80 handler to, or
# that any IR script tags via set_class(_, 133), MUST be in object_defs.json
# with the right flag — otherwise build_class_table.py won't synthesize the
# SYN_PERSON bit and SC_002's GIVE-to-NPC dispatch silently swallows clicks.
# (Prisoner-give-mints regression, May 2026.)  Run with --write to apply
# proposals; pass AUDIT_PERSON_CHECK=0 to bypass.
AUDIT_PERSON_CHECK ?= 1
.PHONY: audit-person-classes
audit-person-classes:
	@if [ "$(AUDIT_PERSON_CHECK)" = "1" ]; then \
		python3 $(TOOLS_DIR)/checks/audit_person_classes.py --check; \
	fi
$(NAME_BANK): audit-person-classes

$(NAME_BANK): $(NAME_BANK_DEPS) $(OBJ_DEFS_JSON) $(ROOM_TABLE_BIN) $(CLASS_TABLE) $(CART_STAMP)
	@mkdir -p $(@D)
	python3 $(TOOLS_DIR)/build/build_name_bank.py $(ROOM_DIR) --obj-defs $(OBJ_DEFS_JSON) --room-table $(ROOM_TABLE_BIN) --class-table $(CLASS_TABLE) -o $@ $(CART_ARG)

# --- Global scripts ---
# Rebuilds whenever any SC_*.dmp source or any converter Python file changes.
# SKIP_INTRO=1 propagates --skip-intro to build_global_scripts.py for the
# intro-skip experiment.
SKIP_INTRO_FLAG = $(if $(SKIP_INTRO),--skip-intro,)

$(PSEUDOROOMS_JSON): $(PSEUDOROOMS_DEPS) $(GLOBAL_SCRIPTS_SRCS)
	python3 $(TOOLS_DIR)/unpack/extract_pseudorooms.py \
		$(sort $(wildcard $(GAME_DATA)/unpacked/DISK*)) \
		-o $(PSEUDOROOMS_JSON)

# Rooms whose scripts call createBoxMatrix() (GAME_BOXMATRIX_ROOMS in
# game_limits).  The per-game regenerate_scripts.sh derives it too; this rule
# lets a fresh tree build game_limits before any script conversion
# (docs/archive/plan_vanilla_and_recipes.md G4).
$(BOX_MATRIX_JSON): $(TOOLS_DIR)/unpack/extract_box_matrix_rooms.py $(GLOBAL_SCRIPTS_SRCS)
	python3 $(TOOLS_DIR)/unpack/extract_box_matrix_rooms.py -o $@

$(CLASS_BIT_MAP_JSON): $(TOOLS_DIR)/convert/scumm2mi64/class_alloc.py \
                       $(TOOLS_DIR)/convert/scumm2mi64/script_scan.py \
                       $(GAME_PATCHES_JSON) \
                       $(GLOBAL_SCRIPTS_SRCS)
	cd $(TOOLS_DIR)/convert && python3 -m scumm2mi64.class_alloc

$(GLOBAL_SCRIPTS_BIN): $(GLOBAL_SCRIPTS_SRCS) $(GLOBAL_SCRIPTS_DEPS) $(OPCODE_OK) $(READER_OK) $(PSEUDOROOMS_JSON)
	python3 $(TOOLS_DIR)/build/build_global_scripts.py \
		$(sort $(wildcard $(GAME_DATA)/unpacked/DISK*)) \
		-o $(GAME_DATA)/global_scripts $(SKIP_INTRO_FLAG) $(GS_BLOB_FLAG) $(CART_ARG)

# The cart's reachable subset of the blob (see GS_PRUNE above).  Reachability
# reads the original SCUMM scripts, the cart's room list and the converted
# room scripts, so all three are prerequisites; a cart with orphan object
# scripts also roots its orphan items' handlers (the orphan bundle, built by
# the rule further down; an empty bundle for a cart that does not opt in).
ifneq ($(GS_PRUNE),)
$(PRUNED_GSCRIPTS): $(GLOBAL_SCRIPTS_BIN) $(GAME_MANIFEST) $(PSEUDOROOMS_JSON) \
                    $(wildcard $(ROOM_DIR)/room_*/scripts.json) \
                    $(TOOLS_DIR)/build/prune_gscripts.py $(TOOLS_DIR)/build/build_global_scripts.py \
                    $(TOOLS_DIR)/lib/scumm_reader.py $(TOOLS_DIR)/convert/disasm_mi64.py \
                    $(TOOLS_DIR)/build/build_orphan_scripts.py \
                    $(GAME_DATA)/orphan/$(CART_NAME)/orphan.bundle
	python3 $(TOOLS_DIR)/build/prune_gscripts.py --cart $(CART_NAME)
endif

# Orphan object scripts (split-cart inventory).  MI1's SC_002 only runs objA's
# verb script, so "use <item> with <object>" reaches the object only because the
# ITEM's own OC re-issues the sentence swapped.  On a split cart an item carried
# from the other cart has no home-room bundle here, the engine's cross-room
# lookup answers "no handler", and the player gets SC_003's "That doesn't seem
# to work."  This packs those handlers into one scripts-only bundle; build_crt.py
# places it and points each donor room's room_table row at it.
$(ORPHAN_BUNDLE): $(TOOLS_DIR)/build/build_orphan_scripts.py \
                  $(TOOLS_DIR)/convert/scumm2mi64/oc.py \
                  $(TOOLS_DIR)/convert/scumm2mi64/util.py \
                  $(OBJ_DEFS_JSON) $(CLASS_BIT_MAP_JSON) \
                  $(GAME_MANIFEST) $(CART_STAMP)
	python3 $(TOOLS_DIR)/build/build_orphan_scripts.py $(CART_ARG)

orphan-scripts: $(ORPHAN_BUNDLE)

# Limb compositor banks (docs/archive/design_runtime_limb_compositor.md): whole-bank
# images for the costumes data/<game>/limb_compositor.json declares, placed by
# build_crt.py.  Re-emitted when the declarations or the tools change (the
# costume and script inputs are the original game files).  A game with no
# declaration file gets no rule and no banks.
ifneq ($(LIMB_COMP),)
# game.json: the shared sprite inks (sprite_shared_inks) every cel is quantized against.
$(LIMB_COMP): $(LIMB_COMP_DECL) $(GAME_MANIFEST) $(TOOLS_DIR)/graphics/limb_compositor.py $(TOOLS_DIR)/graphics/render_costume.py
	python3 $(TOOLS_DIR)/graphics/limb_compositor.py --game $(GAME) emit
endif

# The compositor code ($8000-$8DFF of every compositor bank); build_crt.py
# copies it in front of the emitted tables and data.
$(LC_ROM): lc/lc_bank.s lc/lc_ram.inc lc/lc_bank.cfg $(GAME_LIMITS)
	$(CL65) -t none -I lc -m lc_bank_map.txt --config lc/lc_bank.cfg -o $@ lc/lc_bank.s

# Step 5: Build CRT using Python script, then normalize it for real hardware.
#
# build_crt.py emits a "dense" .crt aimed at VICE: every used bank gets both a
# ROML and a ROMH CHIP packet, and bank 0's ROMH loads at $E000 for Ultimax-mode
# boot. Real EasyFlash programmers reject all-$FF packets and don't recognize
# $E000 as ROMH on bank 0, so an un-normalized cart boots in VICE but NOT on a
# real C64. normalize_crt.py drops the empty packets and rewrites bank 0 ROMH's
# load address to $A000. See docs/architecture.md, "Physical-flash CRT format".
#
# This runs unconditionally because it is a no-op under emulation: VICE's EF
# loader (src/c64/cart/easyflash.c) maps each packet with (chip.start & $2000),
# so $A000 and $E000 land at the identical offset, and it pre-fills the flash
# image with $FF, so dropped packets change nothing. One artifact therefore
# serves both the emulator and the physical cart -- which is the point: the
# manual-step version of this was forgotten every time.
# sprite_retouch.json: the curator's pixel edits to sprite frames, applied
# where render_costume packs every frame (docs/sprite_retouch.md).
$(TARGET): $(call recipe_file,sprite_retouch.json) $(call recipe_file,label_font_glyphs.txt) $(OPT_INPUTS_LIST) $(GAME_PRG) $(STARTUP_ROML) $(STARTUP_ROMH) $(ACTOR_ROM) $(SCROLL_ROM) $(VM_ROM) $(BMPTEXT_ROM) $(SND_ROM) snd/snd_parts.json $(ALL_ROOM_FILES) $(NAME_BANK) $(GLOBAL_SCRIPTS_BIN) $(UNION_BLOB_FILES) $(PRUNED_GSCRIPTS) $(PSEUDOROOMS_JSON) $(GAME_MANIFEST) $(TOOLS_DIR)/build/build_crt.py $(BANK_SHADOW_OK) $(TOOLS_DIR)/graphics/tall_sprites.py $(TOOLS_DIR)/build/normalize_crt.py $(ORPHAN_BUNDLE) $(LIMB_COMP) $(if $(LIMB_COMP),$(LC_ROM),)
	python3 $(TOOLS_DIR)/build/build_crt.py --game $(GAME) $(if $(CART),--cart $(CART),) --hitail-window $(HITAIL_CAP) --output $(TARGET)
	python3 $(TOOLS_DIR)/build/normalize_crt.py $(TARGET) $(TARGET).norm
	mv -f $(TARGET).norm $(TARGET)
	ln -sf $(TARGET) $(TARGET_ALIAS)

# --- Convenience targets ---
rooms: $(ALL_ROOM_FILES)

scripts: $(SCRIPTS_STAMP)

namebank: $(NAME_BANK)

global-scripts: $(GLOBAL_SCRIPTS_BIN)

# Games with limits.persist_union_carts (MI2, Zak) save one persistent-state
# list on every cart, the union over all their carts' global scripts, so a
# cart's build_crt reads EVERY cart's blob.  Each other cart's blob gets its
# own rule here, so `make CART=x` on a fresh tree builds them first (without
# it the first cart built found the next cart's index missing).  cart:blob
# pairs (UNION_BLOBS, defined with the other global-script variables near the
# top: the cart rule lists the files, so they must be set before it).
define UNION_BLOB_RULE
$(GAME_DATA)/global_scripts/$(word 2,$(subst :, ,$(1))).bin: $(GLOBAL_SCRIPTS_SRCS) $(GLOBAL_SCRIPTS_DEPS) $(OPCODE_OK) $(READER_OK) $(PSEUDOROOMS_JSON)
	SCUMM64_CART=$(word 1,$(subst :, ,$(1))) python3 $(TOOLS_DIR)/build/build_global_scripts.py \
		$$(sort $$(wildcard $(GAME_DATA)/unpacked/DISK*)) \
		-o $(GAME_DATA)/global_scripts $(SKIP_INTRO_FLAG) --blob $(word 2,$(subst :, ,$(1))) --cart $(word 1,$(subst :, ,$(1)))
endef
$(foreach p,$(UNION_BLOBS),$(eval $(call UNION_BLOB_RULE,$(p))))

# Copy the cart to a test machine: make deploy TEST_HOST=user@host [TEST_DIR=path]
TEST_DIR ?= .
deploy: $(TARGET)
	@test -n "$(TEST_HOST)" || { echo "deploy: set TEST_HOST=user@host"; exit 1; }
	scp $(TARGET) $(TEST_HOST):$(TEST_DIR)/

clean:
	rm -f $(GAME_PRG) $(STARTUP_O)
	rm -f $(STARTUP_ROML) $(STARTUP_ROMH)
	rm -f $(ACTOR_ROM) $(SCROLL_ROM) $(VM_ROM) $(BMPTEXT_ROM) $(SND_ROM) $(LC_ROM)
	rm -f snd/snd_table.inc snd/snd_mod.inc snd/snd_parts.json snd/parts/*.bin
	rm -f $(TARGET) $(TARGET).norm $(TARGET_ALIAS)
	rm -f *.o *.map *.lbl *_map.txt
	rm -f game/*.o gfx/*.o rom/*.o util/*.o vm/*.o snd/*.o
	rm -f $(OBJ_TABLE) $(ROOM_TABLE_INC) $(GAME_LIMITS)

# Separate target to clean room data (slow to rebuild due to png2prg)
clean-rooms:
	rm -f $(ALL_ROOM_FILES)
	$(foreach d,$(ROOM_DIRS),rm -f $(d)/$(notdir $(d)).wide $(d)/$(notdir $(d)).mask.bin $(d)/$(notdir $(d)).view.zx2;)
	rm -f $(NAME_BANK)
	rm -f $(SCRIPTS_STAMP)

clean-all: clean clean-rooms

run: $(TARGET)
	$${VICE:-x64sc} $(TARGET)

test:
	python3 -m pytest $(TOOLS_DIR)/tests/ -v --ignore=$(TOOLS_DIR)/tests/test_bytecode_validator.py

test-bytecode:
	python3 -m pytest $(TOOLS_DIR)/tests/test_bytecode_validator.py -v

test-all: test test-bytecode

# Re-extract a game's unpacked/ tree from its original files: v3old via
# unpack_v3.py (docs/plans/plan_loom_ega_v3.md M1), v4 via unpack_v4.py
# (docs/archive/plan_vanilla_and_recipes.md M1), v5 via unpack_v5.py
# (docs/archive/plan_mi2_boot_slice.md), v3 FM-Towns via unpack_v3towns.py
# (docs/plans/plan_zak_fmtowns_v3.md M0): game.json extract.tool names the
# unpacker, else unpack_v<scumm_version>.py.  Deterministic.  The original
# files are read from data/<game>/local.json "source_local"; UNPACK_ARGS passes
# options through, e.g. UNPACK_ARGS="--src DIR" or "--input-id NEW" (a release
# game.json extract.inputs does not list).
UNPACK_ARGS ?=
# Rebuild every derived file of the game from inputs + decisions, in order
# (steps in data/<game>/provenance.json; docs/archive/plan_vanilla_and_recipes.md M1).
derived: $(ZX02_BIN)
	cd .. && python3 tools/build/rebuild_derived.py --game $(GAME)

# A slot's current value in its external format (plan M7):
#   make export-slot SLOT=room/33/view | room/33/objimg | font/panel
# (not "export": that word is a make directive.)
export-slot:
	cd .. && python3 tools/graphics/export_slot.py --game $(GAME) $(SLOT)

unpack:
	python3 $(TOOLS_DIR)/unpack/$$(python3 -c "import json, os; m = json.load(open('../data/$(GAME)/game.json')); print(os.path.basename(m.get('extract', {}).get('tool', '')) or 'unpack_v%d.py' % m['scumm_version'])") --game $(GAME) $(UNPACK_ARGS)

check-mem:
	python3 $(TOOLS_DIR)/checks/check_mem_collisions.py --aliases-only

.PHONY: all clean clean-rooms clean-all rooms scripts namebank global-scripts orphan-scripts run deploy test test-bytecode test-all check-mem check-reader unpack derived check-prereqs
