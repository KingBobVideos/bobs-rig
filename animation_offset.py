# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Interactive animation offsets integrated into Bob's Rig.

Only an active offset session intercepts transform keys. Selection and navigation
remain Blender-owned; Discard restores the source action.
"""
import math
import time
import bpy
import blf
import gpu
from bpy.app.handlers import persistent
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils
from mathutils import Vector, Matrix, Quaternion, Euler
from .offset_math import (EPS, WHEEL_STEPS, NAV_EVENTS, AXES, navigation_item,
    mouse_angle_step, offset_at, clip_axis_line, next_axis_constraint,
    pivot_coordinates, frame_id)
from .offset_curves import ChannelGroup, NativeOffsets, action_curves, OFFSET_PREFIX
from . import offset_native

_ACTIVE = None


class AnimationSession:
    """A plain Python session. No window-wide modal handler while idle."""
    def __init__(self):
        self.reporter = None

    def report(self, level, message):
        if self.reporter is not None:
            self.reporter(level, message)
        else:
            print('Animation Transform:', message)

    def target(self, name):
        return self.obj if self.object_mode else self.obj.pose.bones[name]

    def selection(self, context):
        if self.object_mode:
            if context.object == self.obj and self.obj.select_get() and len(context.selected_objects) == 1:
                return [self.obj], self.obj
            return [], None
        return list(context.selected_pose_bones or []), context.active_pose_bone

    def valid(self):
        try:
            return (self.window.screen == self.screen and self.area.type == 'VIEW_3D'
                    and any(a == self.area for a in self.screen.areas)
                    and any(r == self.region for r in self.area.regions)
                    and self.obj.mode == self.start_mode and self.obj.animation_data is not None
                    and self.obj.animation_data.action == self.action
                    and getattr(self.obj.animation_data, 'action_slot', None) == self.slot)
        except (ReferenceError, AttributeError):
            return False

    def start(self, context):
        global _ACTIVE
        self._draw_handle = None
        self.mode_visuals = False
        self._viewport_appearance = None
        self.groups = {}
        self.auto_key_enabled = False
        try:
            self.obj = context.object
            self.start_mode = context.mode
            self.object_mode = context.mode == 'OBJECT'
            selected, bone = self.selection(context)
            self.bone = bone
            self.scene = context.scene
            self.area = context.area
            self.region = next(r for r in self.area.regions if r.type == 'WINDOW')
            self.rv3d = self.area.spaces.active.region_3d
            self.window = context.window
            self.screen = context.screen
            self.frame = self.scene.frame_current
            self.subframe = self.scene.frame_subframe
            self.entry_frame, self.entry_subframe = self.frame, self.subframe
            ad = self.obj.animation_data
            if ad is None or ad.action is None:
                raise ValueError("The target needs an active Action with keyframes.")
            if self.object_mode and not any(fc.data_path in {'location','rotation_euler','rotation_quaternion','scale'}
                                            and len(fc.keyframe_points) for fc in action_curves(ad)):
                raise ValueError("No object transform keys. Use Pose Mode for bone animation.")
            if getattr(ad, 'use_tweak_mode', False):
                raise ValueError("Exit NLA Tweak Mode first.")
            if getattr(ad, 'use_nla', False) and any(not t.mute and len(t.strips) for t in ad.nla_tracks):
                raise ValueError("Mute NLA tracks or bake them to an Action before offsetting.")
            if getattr(ad, 'action_blend_type', 'REPLACE') != 'REPLACE' or abs(getattr(ad, 'action_influence', 1.0) - 1) > EPS:
                raise ValueError("The active Action must use Replace blending at full influence.")
            self.source_action = ad.action
            self.source_slot = getattr(ad, 'action_slot', None)
            self.source_action.use_fake_user = True
            self.action = self.source_action.copy()
            self.action.name = self.source_action.name + ' | Offset'
            ad.action = self.action
            if self.source_slot is not None:
                ad.action_slot = self.action.slots[self.source_slot.identifier]
            self.slot = getattr(ad, 'action_slot', None)
            self.states = {}
            self.filters = {}
            self.editor_pending = None
            self.native_history = {}
            self.has_selection = False
            self.selected_names = []
            self.native_selected_names = []
            self.native_active_name = None
            self.sync_selection(selected, bone)
            self.external_selection_dirty = False
            self.kind = None
            self.undo_stack = []
            self.redo_stack = []
            self.gesture_before = None
            self.axis = None
            self.numeric = ''
            self.fine = False
            self.native_transform = None
            offset_native.capture(self)
            self.native_auto_key = self.scene.tool_settings.use_keyframe_insert_auto
            self.scene.tool_settings.use_keyframe_insert_auto = False
            _ACTIVE = self
            self.enter_mode_appearance()
            self.update_draw_handler()
            self.area.tag_redraw()
            return {'FINISHED'}
        except Exception as exc:
            if getattr(self, "states", None):
                self.finish(cancel=True)
            else:
                self.cleanup()
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}

    def save_bone_state(self):
        if self.states and self.bone is not None and self.bone.name in self.states:
            self.states[self.bone.name]['keyed_mode'] = self.keyed_mode
            self.states[self.bone.name]['auto_key'] = self.auto_key

    def activate_bone(self, bone):
        self.save_bone_state()
        if bone.name not in self.states:
            ad = self.obj.animation_data
            rotation_mode = bone.rotation_mode
            if rotation_mode == 'AXIS_ANGLE':
                raise ValueError("Axis-angle rotation is not supported in this version.")
            rot_prop = 'rotation_quaternion' if rotation_mode == 'QUATERNION' else 'rotation_euler'
            curves = action_curves(ad)
            specs = {'G': ('location', 3), 'R': (rot_prop, 4 if rot_prop.endswith('quaternion') else 3), 'S': ('scale', 3)}
            paths = {p if self.object_mode else bone.path_from_id(p) for p, _ in specs.values()}
            relevant = [fc for fc in curves if fc.data_path in paths]
            frames = {frame_id(k.co.x) for fc in relevant for k in fc.keyframe_points}
            if not frames:
                frames = {self.current_time()}
            if any(fc.lock or fc.mute or len(fc.modifiers) or len(fc.sampled_points) for fc in relevant):
                raise ValueError("Unlock/unmute transform curves and remove their modifiers or sampled data first.")
            if any(fc.data_path in paths for fc in ad.drivers):
                raise ValueError("Driven transform channels are not supported in this version.")
            self.states[bone.name] = dict(
                groups={kind: ChannelGroup(curves, bone, p, n, frames) for kind, (p, n) in specs.items()},
                offsets={k: self.neutral(k) for k in 'GRS'},
                offset_keys={k: {} for k in 'GRS'}, original_frames=sorted(frames),
                rotation_mode=rotation_mode, keyed_mode=self.auto_key_enabled, auto_key=self.auto_key_enabled, pending={}, native=NativeOffsets(bone, curves))
            self.native_history[bone.name] = {}
            for fc in relevant:
                fc.lock = True
        self.bone = bone
        state = self.states[bone.name]
        for key, val in state.items():
            setattr(self, key, val)
        if self.keyed_mode:
            for k in 'GRS':
                if k in self.pending and self.pending[k][0] == self.current_time():
                    self.offsets[k] = self.pending[k][1].copy()
                elif self.offset_keys[k]:
                    self.offsets[k] = self.native.evaluate(k, self.current_time())
        self.has_selection = True
        self.area.tag_redraw()

    def sync_selection(self, selected, active, prepare=False):
        """Observe Blender selection without taking ownership of it.

        A selection is not an edit. Only prepare animation channels when an
        actual offset command needs them. Never set selection flags or call
        a selection operator here: Blender owns click, box, circle, lasso,
        select-all, invert, and custom selection keymaps.
        """
        selected = [pb for pb in selected if pb.id_data == self.obj]
        names = [pb.name for pb in selected]
        active_name = (active.name if active is not None and active.id_data == self.obj
                       and active.name in names else None)
        changed = (set(names) != set(self.native_selected_names)
                   or active_name != self.native_active_name)
        self.native_selected_names = names
        self.native_active_name = active_name
        supported = []
        for bone in selected:
            if bone.name not in self.states:
                if not prepare:
                    continue
                try:
                    self.activate_bone(bone)
                except ValueError as exc:
                    self.report({'WARNING'}, f"{bone.name}: {exc}")
                    continue
            supported.append(bone.name)
        self.selected_names = supported
        self.has_selection = bool(supported)
        if supported:
            name = active_name if active_name in supported else supported[-1]
            if self.bone is None or self.bone.name != name or prepare:
                self.activate_bone(self.target(name))
        if changed or prepare:
            self.area.tag_redraw()

    def bind_name(self, name):
        # Switch the working references without changing Blender's real selection.
        self.activate_bone(self.target(name))

    def for_selected(self, callback):
        active = self.bone.name
        try:
            for name in self.selected_names:
                self.bind_name(name)
                callback()
        finally:
            self.bind_name(active)
            self.has_selection = bool(self.selected_names)

    def neutral(self, kind):
        return Quaternion() if kind == 'R' else Vector((1, 1, 1) if kind == 'S' else (0, 0, 0))

    def current_time(self):
        return frame_id(self.frame + self.subframe)

    def refresh(self):
        self.action.update_tag()
        self.obj.update_tag()
        self.scene.frame_set(self.frame, subframe=self.subframe)
        offset_native.capture(self)
        for area in self.screen.areas:
            if area.type in {'VIEW_3D', 'DOPESHEET_EDITOR', 'GRAPH_EDITOR'}:
                area.tag_redraw()

    def rebuild(self, kind):
        group = self.groups[kind]
        value = self.offsets[kind]
        keys = self.offset_keys[kind]
        if kind in self.pending:
            frame, value, _ = self.pending[kind]
            group.varying(keys | {frame: value}, kind, self.rotation_mode, self.neutral(kind))
            return
        if keys:
            group.varying(keys, kind, self.rotation_mode, self.neutral(kind), self.native.evaluator(kind))
        elif kind == 'R':
            group.rotate(value, self.rotation_mode)
        elif (value - self.neutral(kind)).length < EPS:
            group.restore()
        else:
            group.affine(value, scale=(kind == 'S'))

    def apply(self, kind, value, refresh=True, force_key=False):
        stale_preview = self.keyed_mode and self.auto_key and kind in self.pending
        if tuple(value) == tuple(self.offsets[kind]) and not (force_key and self.keyed_mode) and not stale_preview:
            self.area.tag_redraw()
            return
        previous = self.offsets[kind].copy()
        self.offsets[kind] = value.copy()
        if self.keyed_mode and not self.auto_key:
            baseline = self.pending[kind][2] if kind in self.pending else previous
            self.pending[kind] = (self.current_time(), value.copy(), baseline.copy())
        elif self.keyed_mode:
            self.pending.pop(kind, None)
            self.native.key(kind, self.current_time(), value)
            self.offset_keys[kind] = self.native.keyed_values(kind)
            self.native_history[self.bone.name] = self.native.snapshot()
        self.rebuild(kind)
        if refresh:
            self.refresh()

    def reset_selected(self, kind):
        self.commit_gesture()
        before = self.capture_history(self.selected_names)
        self.for_selected(lambda: self.apply(kind, self.neutral(kind), refresh=False, force_key=True))
        self.refresh()
        self.record_history(before, 'Reset offset')

    def keyframe_mode_active(self):
        return self.auto_key_enabled

    def toggle_auto_key(self):
        self.commit_gesture()
        before = self.capture_history(list(self.states))
        self.auto_key_enabled = not self.auto_key_enabled
        for state in self.states.values():
            state['auto_key'] = self.auto_key_enabled
            state['keyed_mode'] = (self.auto_key_enabled or bool(state['pending'])
                                   or any(state['offset_keys'].values()))
        if self.bone and self.bone.name in self.states:
            state = self.states[self.bone.name]
            self.auto_key = state['auto_key']
            self.keyed_mode = state['keyed_mode']
        self.record_history(before, 'Toggle Auto Key')
        self.area.tag_redraw()

    def insert_offsets(self):
        # I is the one-step Loc/Rot/Scale version of the K menu.
        self.insert_manual_offsets('GRS')

    def insert_manual_offsets(self, kinds):
        """Insert chosen offset channels immediately, preserving session rollback."""
        self.commit_gesture()
        before = self.capture_history(self.selected_names)
        def insert():
            self.auto_key = self.auto_key_enabled
            self.states[self.bone.name]['auto_key'] = self.auto_key_enabled
            self.keyed_mode = True
            self.states[self.bone.name]['keyed_mode'] = True
            for kind in kinds:
                self.native.key(kind, self.current_time(), self.offsets[kind])
                self.pending.pop(kind, None)
                self.offset_keys[kind] = self.native.keyed_values(kind)
                self.rebuild(kind)
            self.native_history[self.bone.name] = self.native.snapshot()
        self.for_selected(insert)
        self.refresh()
        self.record_history(before, 'Insert selected offset keys')

    def clear_pending(self, refresh=True):
        """Unkeyed manual edits are previews, not new animation keys."""
        active = self.bone.name if self.bone else None
        changed = False
        try:
            for name, state in self.states.items():
                if not state['pending']:
                    continue
                self.bind_name(name)
                pending = dict(self.pending)
                self.pending.clear()
                for kind, (_, _, baseline) in pending.items():
                    self.offsets[kind] = (self.native.evaluate(kind, self.current_time())
                                          if self.offset_keys[kind] else baseline.copy())
                    self.rebuild(kind)
                changed = True
        finally:
            if active:
                self.bind_name(active)
        if changed and refresh:
            self.refresh()
        return changed

    def delete_offsets(self):
        self.commit_gesture()
        before = self.capture_history(self.selected_names)
        def delete():
            for kind in 'GRS':
                keys = self.offset_keys[kind]
                preview=self.pending.pop(kind,None)
                had_key=self.current_time() in keys
                if not had_key and preview is None:
                    continue
                if had_key:
                    self.native.delete(kind, self.current_time())
                self.offset_keys[kind] = self.native.keyed_values(kind)
                self.offsets[kind] = (preview[2].copy() if preview and not had_key and not self.offset_keys[kind]
                                      else self.native.evaluate(kind, self.current_time()))
                self.native_history[self.bone.name] = self.native.snapshot()
                self.rebuild(kind)
        self.for_selected(delete)
        self.refresh()
        self.record_history(before, 'Delete offset keys')

    def sync_playback_frame(self):
        # Native playback owns the scene clock. Never frame_set from its timer.
        frame, subframe = self.scene.frame_current, self.scene.frame_subframe
        if (frame, subframe) == (self.frame, self.subframe):
            return
        self.clear_pending(refresh=False)
        self.frame, self.subframe = frame, subframe
        time = self.current_time()
        for state in self.states.values():
            if state['keyed_mode']:
                for kind, keys in state['offset_keys'].items():
                    if keys:
                        state['offsets'][kind] = state['native'].evaluate(kind, time)
        self.area.tag_redraw()

    def stop_playback(self, context):
        if self.window.screen.is_animation_playing:
            with context.temp_override(window=self.window, area=self.area, region=self.region):
                bpy.ops.screen.animation_cancel(restore_frame=False)
        self.sync_playback_frame()

    def toggle_playback(self, context):
        # Confirm the current gesture, but keep the offset session open.
        self.commit_gesture()
        if self.window.screen.is_animation_playing:
            self.stop_playback(context)
        else:
            with context.temp_override(window=self.window, area=self.area, region=self.region):
                bpy.ops.screen.animation_play()
        self.area.tag_redraw()

    def go_to_frame(self, frame):
        self.commit_gesture()
        self.clear_pending()
        self.frame = math.floor(frame)
        self.subframe = frame - self.frame
        for state in self.states.values():
            if state['keyed_mode']:
                for kind, keys in state['offset_keys'].items():
                    if keys:
                        state['offsets'][kind] = state['native'].evaluate(kind, frame)
        self.scene.frame_set(self.frame, subframe=self.subframe)
        for area in self.screen.areas:
            if area.type in {'VIEW_3D', 'DOPESHEET_EDITOR', 'GRAPH_EDITOR'}:
                area.tag_redraw()

    def step_frame(self, event):
        f = self.current_time()
        if event.type in {'LEFT_ARROW', 'RIGHT_ARROW'}:
            direction = -1 if event.type == 'LEFT_ARROW' else 1
            target = (self.scene.frame_start if direction < 0 else self.scene.frame_end) if event.shift else f + direction
        else:
            times = sorted({t for name in self.selected_names for t in self.states[name]['original_frames']} | {t for name in self.selected_names for keys in self.states[name]['offset_keys'].values() for t in keys})
            if event.type == 'UP_ARROW':
                target = next((t for t in times if t > f + EPS), f)
            else:
                target = next((t for t in reversed(times) if t < f - EPS), f)
        self.go_to_frame(target)

    def capture_history(self, names):
        """Store logical offsets, never Blender RNA objects or evaluated pose caches."""
        result = {}
        for name in names:
            state = self.states[name]
            keys = {k: {f: v.copy() for f, v in state['offset_keys'][k].items()} for k in 'GRS'}
            # For keyed channels the value at the current frame is derived,
            # so scrubbing must not look like an edit or invalidate redo.
            offsets = {k: (self.neutral(k) if keys[k] else state['offsets'][k].copy()) for k in 'GRS'}
            result[name] = dict(session_auto_key=self.auto_key_enabled, auto_key=state['auto_key'], pending={k:(f,v.copy(),b.copy()) for k,(f,v,b) in state['pending'].items()}, keyed_mode=state['keyed_mode'], offsets=offsets, offset_keys=keys, native=state['native'].snapshot())
        return result

    @staticmethod
    def history_signature(state):
        return (state['session_auto_key'], state['keyed_mode'], state['auto_key'], tuple((k,f,tuple(v),tuple(b)) for k,(f,v,b) in sorted(state['pending'].items())), state['native'], tuple(
            (k, tuple(state['offsets'][k]), tuple((f, tuple(v)) for f, v in sorted(state['offset_keys'][k].items())))
            for k in 'GRS'))

    def record_history(self, before, label):
        after = self.capture_history(before)
        changed = [n for n in before if self.history_signature(before[n]) != self.history_signature(after[n])]
        if not changed:
            return
        self.undo_stack.append((label, self.current_time(), {n: before[n] for n in changed}, {n: after[n] for n in changed}))
        # Bound memory use in long animation sessions.
        if len(self.undo_stack) > 100:
            del self.undo_stack[0]
        self.redo_stack.clear()
        self.area.tag_redraw()

    def restore_history(self, target):
        active = self.bone.name
        try:
            for name, saved in target.items():
                self.bind_name(name)
                self.auto_key_enabled = saved['session_auto_key']
                self.auto_key = saved['auto_key']
                self.states[name]['auto_key'] = self.auto_key
                self.pending.clear()
                self.pending.update({k:(f,v.copy(),b.copy()) for k,(f,v,b) in saved['pending'].items()})
                self.keyed_mode = saved['keyed_mode']
                self.states[name]['keyed_mode'] = self.keyed_mode
                self.native.restore(saved['native'])
                self.native_history[name] = self.native.snapshot()
                for k in 'GRS':
                    self.offset_keys[k] = self.native.keyed_values(k)
                    self.offsets[k] = self.native.evaluate(k, self.current_time()) if self.offset_keys[k] else saved['offsets'][k].copy()
                    self.groups[k].restore()
                    self.rebuild(k)
        finally:
            for state in self.states.values():
                state['auto_key'] = self.auto_key_enabled
                if self.auto_key_enabled:
                    state['keyed_mode'] = True
            self.auto_key = self.auto_key_enabled
            self.bind_name(active)
            self.has_selection = bool(self.selected_names)
        self.refresh()

    def sync_native_edits(self, flush=False):
        """Rebuild real animation when native editors change temporary curves.
        Debounce history so a drag is normally one undo entry, not one per tick.
        """
        if self.kind is not None or not self.states:
            return
        active = self.bone.name
        changes = {name: state['native'].snapshot() for name, state in self.states.items()
                   if state['native'].created}
        changed = {name: data for name, data in changes.items() if data != self.native_history.get(name, {})}
        if changed:
            if self.editor_pending is None:
                self.editor_pending = ({}, time.monotonic())
            before = self.editor_pending[0]
            try:
                for name, data in changed.items():
                    self.bind_name(name)
                    old = self.capture_history([name])[name]
                    old['native'] = self.native_history.get(name, {})
                    # The logical key cache still represents the preceding editor state.
                    before.setdefault(name, old)
                    self.native_history[name] = data
                    for k in 'GRS':
                        had = bool(self.offset_keys[k])
                        keys = self.native.keyed_values(k)
                        if not had and not keys:
                            continue
                        self.offset_keys[k] = keys
                        self.offsets[k] = self.native.evaluate(k, self.current_time())
                        self.groups[k].restore()
                        self.rebuild(k)
                    self.states[name]['keyed_mode'] = self.keyed_mode = True
            finally:
                self.bind_name(active)
                self.has_selection = bool(self.selected_names)
            self.refresh()
            self.editor_pending = (before, time.monotonic())
        if self.editor_pending is not None and (flush or time.monotonic()-self.editor_pending[1] >= 0.35):
            before = self.editor_pending[0]
            self.editor_pending = None
            self.record_history(before, 'Edit offset curves')

    offsets_only = False

    def toggle_offset_filter(self):
        if self.offsets_only:
            self.restore_filters()
        else:
            self.enable_offset_filters()
        self.area.tag_redraw()

    def enable_offset_filters(self):
        self.offsets_only = True
        self.sync_offset_filters(preload=True)
        bpy.msgbus.clear_by_owner(self)
        for prop in ('type', 'ui_type'):
            bpy.msgbus.subscribe_rna(key=(bpy.types.Area, prop), owner=self,
                                     args=(self,), notify=type(self).on_offset_editor_change)

    def on_offset_editor_change(self):
        if _ACTIVE is self and self.offsets_only and self.valid():
            self.sync_offset_filters(preload=True)

    def sync_offset_filters(self, preload=False):
        if not self.offsets_only:
            return
        # Blender caches each editor's settings in a separate Space. Prime
        # inactive editors before switching, and cover newly created spaces
        # on Area changes. The session timer only checks visible editors.
        prefix = OFFSET_PREFIX.strip()
        for area in self.screen.areas:
            spaces = area.spaces if preload else (area.spaces.active,)
            for space in spaces:
                if space.type not in {'DOPESHEET_EDITOR', 'GRAPH_EDITOR'}:
                    continue
                ds = space.dopesheet
                key = space.as_pointer()
                if key not in self.filters:
                    self.filters[key] = ds.filter_text
                if ds.filter_text != prefix:
                    ds.filter_text = prefix
                    if space == area.spaces.active:
                        area.tag_redraw()

    def restore_filters(self):
        self.offsets_only = False
        bpy.msgbus.clear_by_owner(self)
        if not self.filters:
            return
        try:
            # Include inactive spaces and skip editors that have been closed.
            for area in self.screen.areas:
                for space in area.spaces:
                    old = self.filters.get(space.as_pointer())
                    if old is not None and space.type in {'DOPESHEET_EDITOR', 'GRAPH_EDITOR'}:
                        space.dopesheet.filter_text = old
                        area.tag_redraw()
        except ReferenceError:
            pass
        finally:
            self.filters.clear()

    def commit_gesture(self):
        before = self.gesture_before
        kind = self.kind
        self.kind = None
        self.gesture_before = None
        self.update_draw_handler()
        if before is not None:
            self.record_history(before, {'G': 'Grab', 'R': 'Rotate', 'S': 'Scale'}.get(kind, 'Transform'))
        if kind is not None:
            self.area.tag_redraw()

    def cancel_gesture(self):
        before = self.gesture_before
        self.kind = None
        self.gesture_before = None
        self.update_draw_handler()
        if before is not None:
            self.restore_history(before)

    def undo_redo(self, redo=False):
        # A transform still in progress is one edit, not one per mouse event.
        self.commit_gesture()
        source = self.redo_stack if redo else self.undo_stack
        destination = self.undo_stack if redo else self.redo_stack
        if not source:
            self.report({'INFO'}, 'Nothing to redo' if redo else 'Nothing to undo')
            return
        entry = source[-1]
        label, frame, before, after = entry
        self.restore_history(after if redo else before)
        source.pop()
        destination.append(entry)
        self.report({'INFO'}, f"{'Redo' if redo else 'Undo'}: {label} (frame {frame:g})")

    def mouse_xy(self, event):
        return Vector((event.mouse_x - self.region.x, event.mouse_y - self.region.y))

    def begin(self, kind, event):
        self.commit_gesture()
        self.gesture_before = self.capture_history(self.selected_names)
        self.kind = kind
        self.axis = None
        slot = self.scene.transform_orientation_slots[0]
        self.default_orientation = slot.type
        self.custom_basis = None
        self.custom_name = ''
        custom = slot.custom_orientation
        if custom is not None and self.default_orientation not in {'GLOBAL', 'LOCAL', 'NORMAL', 'GIMBAL', 'VIEW', 'CURSOR', 'PARENT'}:
            self.custom_basis = custom.matrix.to_quaternion().to_matrix()
            self.custom_name = custom.name
            self.default_orientation = 'CUSTOM'
        if self.default_orientation not in {'GLOBAL', 'LOCAL', 'NORMAL', 'GIMBAL', 'VIEW', 'CURSOR', 'PARENT', 'CUSTOM'} or (self.default_orientation == 'CUSTOM' and self.custom_basis is None):
            self.default_orientation = 'GLOBAL'
        self.orientation = self.default_orientation
        self.plane = False
        self.ctrl = event.ctrl
        self.numeric = ''
        self.start = self.mouse_xy(event)
        self.last = self.start.copy()
        self.fine = event.shift
        self.gesture = {}
        self.for_selected(lambda: self.capture_geometry(kind))
        self.active_gesture_bone = self.bone.name
        active = self.gesture[self.active_gesture_bone]
        self.pivot_mode = self.scene.tool_settings.transform_pivot_point
        # Shared transforms affect only the highest selected bones in each
        # chain; descendants already inherit their parent's movement.
        self.gesture_roots = set(self.gesture)
        if self.pivot_mode != 'INDIVIDUAL_ORIGINS' and kind in 'RS':
            for name in self.gesture:
                parent = self.target(name).parent
                while parent is not None:
                    if parent.name in self.gesture:
                        self.gesture_roots.discard(name)
                        break
                    parent = parent.parent
        self.pivot = Vector(pivot_coordinates(self.pivot_mode,
            [data['pivot'] for name, data in self.gesture.items() if name in self.gesture_roots],
            active['pivot'], self.scene.cursor.location))
        center = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, self.pivot)
        self.scale_pivot = center if center is not None else Vector((self.region.width / 2, self.region.height / 2))
        self.view_axis = self.rv3d.view_rotation @ Vector((0, 0, 1))
        self.view_right = self.rv3d.view_rotation @ Vector((1, 0, 0))
        self.view_up = self.rv3d.view_rotation @ Vector((0, 1, 0))
        if kind == 'R':
            self.trackball = False
            self.reset_rotation_input(event)
        self.update_draw_handler()
        self.area.tag_redraw()

    def capture_geometry(self, kind):
        # The translation channel coordinate system incorporates rest pose,
        # parent pose and Blender's bone inheritance settings at this frame.
        pb = self.bone
        if self.object_mode:
            parent = pb.matrix_world @ pb.matrix_basis.inverted_safe()
            channel = parent.to_3x3()
            local = pb.matrix_world.to_quaternion()
            pivot = pb.matrix_world.translation.copy()
        else:
            pivot = self.obj.matrix_world @ pb.head
            def pose_from_basis(basis):
                if pb.parent:
                    return pb.bone.convert_local_to_pose(basis, pb.bone.matrix_local,
                        parent_matrix=pb.parent.matrix, parent_matrix_local=pb.parent.bone.matrix_local)
                return pb.bone.convert_local_to_pose(basis, pb.bone.matrix_local)
            basis = pb.matrix_basis.copy()
            origin = pose_from_basis(basis).translation
            columns = []
            for i in range(3):
                b = basis.copy()
                v = b.translation.copy()
                v[i] += 1
                b.translation = v
                columns.append(self.obj.matrix_world.to_3x3() @ (pose_from_basis(b).translation - origin))
            channel = Matrix(columns).transposed()
            local = (self.obj.matrix_world @ pb.matrix).to_quaternion()
            parent = self.obj.matrix_world @ pb.parent.matrix if pb.parent else self.obj.matrix_world
        base = self.offsets[kind].copy()
        # Euler gimbal axes are instantaneous axes, not necessarily orthogonal.
        # Compute their directions from the change in the Euler rotation matrix.
        gimbal = local.to_matrix()
        if pb.rotation_mode in {'XYZ', 'XZY', 'YXZ', 'YZX', 'ZXY', 'ZYX'}:
            e = pb.rotation_euler.copy()
            q = e.to_quaternion()
            axes = []
            for i in range(3):
                perturbed = e.copy()
                perturbed[i] += 0.001
                delta = perturbed.to_quaternion() @ q.inverted()
                axes.append((channel.to_quaternion() @ delta.axis).normalized())
            gimbal = Matrix(axes).transposed()
        self.gesture[pb.name] = dict(
            base=base, rotation_base=base.copy(),
            location_base=self.offsets['G'].copy(),
            orbit_origin=pivot,
            gesture_keys={f: v.copy() for f, v in self.offset_keys[kind].items()},
            world_to_channel=channel.inverted_safe(), channel_rotation=channel.to_quaternion(),
            local_to_world=local,
            parent_basis=parent.to_quaternion().to_matrix(),
            gimbal_basis=gimbal,
            pivot=pivot)

    def apply_gesture(self):
        kind = self.kind
        pending = {}
        def calculate():
            name = self.bone.name
            if name not in self.gesture_roots:
                return
            data = self.gesture[name]
            for attr in ('base', 'rotation_base', 'world_to_channel', 'channel_rotation', 'local_to_world'):
                setattr(self, attr, data[attr])
            value = self.compute()
            changes = {kind: value}
            if kind in 'RS' and self.pivot_mode != 'INDIVIDUAL_ORIGINS':
                radial = data['orbit_origin'] - self.pivot
                if kind == 'R':
                    q = value @ data['rotation_base'].inverted()
                    world_q = data['channel_rotation'] @ q @ data['channel_rotation'].inverted()
                    world_delta = world_q @ radial - radial
                else:
                    # Apply the same scale gesture to the bone's position.
                    # The channel-scale approximation remains shear-free.
                    factor = self.gesture_scale_factor
                    if self.axis is None:
                        world_delta = radial * (factor - 1)
                    else:
                        axis = self.world_axis(self.axis)
                        along = axis * radial.dot(axis)
                        world_delta = (radial - along if self.plane else along) * (factor - 1)
                local_delta = data['world_to_channel'] @ world_delta
                for i, locked in enumerate(self.bone.lock_location):
                    if locked or (not self.object_mode and self.bone.bone.use_connect):
                        local_delta[i] = 0
                    elif abs(local_delta[i]) < EPS:
                        local_delta[i] = 0
                changes['G'] = data['location_base'] + local_delta
            pending[name] = changes
        self.for_selected(calculate)
        # Compute all changes before editing curves, then evaluate once.
        def write():
            for k, value in pending.get(self.bone.name, {}).items():
                self.apply(k, value, refresh=False)
        self.for_selected(write)
        self.refresh()

    def reset_rotation_input(self, event):
        # Keep the original gesture snapshot for RMB cancellation.
        for name, data in self.gesture.items():
            data['rotation_base'] = self.states[name]['offsets']['R'].copy()
            # Switching between trackball and regular rotation starts a new
            # input segment, without losing already-applied orbital movement.
            data['location_base'] = self.states[name]['offsets']['G'].copy()
            data['orbit_origin'] = (self.obj.matrix_world.translation.copy() if self.object_mode else self.obj.matrix_world @ self.target(name).head)
        self.start = self.mouse_xy(event)
        self.last = self.start.copy()
        self.rotation_angle = 0.0
        self.track_motion = Vector((0.0, 0.0))
        center = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, self.pivot)
        self.screen_pivot = center if center is not None else Vector((self.region.width / 2, self.region.height / 2))
        self.numeric = ''

    def toggle_trackball(self, event):
        self.trackball = not self.trackball
        self.axis = None
        self.plane = False
        self.orientation = self.default_orientation
        self.reset_rotation_input(event)
        self.area.tag_redraw()

    def update_mouse(self, event):
        current = self.mouse_xy(event)
        self.fine = event.shift
        self.ctrl = event.ctrl
        if self.kind == 'R':
            speed = 1.0 / 30.0 if self.fine else 1.0
            if self.trackball:
                self.track_motion += (current - self.last) * speed
            else:
                self.rotation_angle += mouse_angle_step(self.last, current, self.screen_pivot) * speed
        self.last = current
        self.apply_gesture()

    def wheel_zoom(self, context, event, item=None):
        # Wheel input is a discrete zoom step, not a mouse-drag invocation.
        # EXEC_DEFAULT avoids starting a nested zoom modal operator.
        self.commit_gesture()
        step = WHEEL_STEPS[event.type]
        xy = self.mouse_xy(event)
        try:
            with context.temp_override(window=self.window, area=self.area, region=self.region):
                if not bpy.ops.view3d.zoom.poll():
                    raise RuntimeError('Zoom is unavailable')
                kwargs = dict(delta=step, mx=int(xy.x), my=int(xy.y))
                if item is not None and item.idname == 'view3d.zoom':
                    props = item.properties
                    if props.is_property_set('delta') and props.delta:
                        kwargs['delta'] = props.delta
                    if props.is_property_set('use_cursor_init'):
                        kwargs['use_cursor_init'] = props.use_cursor_init
                result = bpy.ops.view3d.zoom('EXEC_DEFAULT', **kwargs)
            if 'FINISHED' not in result:
                raise RuntimeError('Zoom did not finish')
        except (RuntimeError, TypeError, ValueError, AttributeError):
            # Last resort if the native operator cannot run from this context.
            if self.rv3d.view_perspective == 'CAMERA':
                self.rv3d.view_camera_zoom = max(-30, min(600, self.rv3d.view_camera_zoom + step * 10))
            else:
                self.rv3d.view_distance = max(0.0001, self.rv3d.view_distance * (0.83 ** step))
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def native_navigation(self, context, event, item):
        # Native operators own their own mouse modal handlers. We do not update
        # RegionView3D ourselves or invert any axes. End the offset gesture so
        # changing the view cannot change the already-applied offset.
        if self.kind is not None:
            self.commit_gesture()
            self.area.tag_redraw()
        if item is None:
            return {'RUNNING_MODAL', 'PASS_THROUGH'}
        try:
            category, name = item.idname.split('.', 1)
            op = getattr(getattr(bpy.ops, category), name)
            props = item.properties
            kwargs = {prop.identifier: getattr(props, prop.identifier)
                      for prop in props.bl_rna.properties
                      if prop.identifier != 'rna_type' and
                      props.is_property_set(prop.identifier)}
            with context.temp_override(window=self.window, area=self.area, region=self.region):
                if not op.poll():
                    return {'RUNNING_MODAL', 'PASS_THROUGH'}
                result = op('INVOKE_DEFAULT', **kwargs)
            if 'RUNNING_MODAL' in result or 'FINISHED' in result:
                return {'RUNNING_MODAL'}
        except (RuntimeError, TypeError, ValueError, AttributeError):
            # If a custom binding cannot be invoked here, let the normal keymap
            # process it instead of swallowing the navigation shortcut.
            pass
        return {'RUNNING_MODAL', 'PASS_THROUGH'}

    def orientation_basis(self, data):
        orient = self.orientation
        if orient == 'LOCAL':
            return data['local_to_world'].to_matrix()
        if orient == 'NORMAL':
            # Pose-mode normal: use active bone's oriented frame for multi-selection.
            return self.gesture[self.active_gesture_bone]['local_to_world'].to_matrix()
        if orient == 'PARENT':
            return data['parent_basis']
        if orient == 'GIMBAL':
            return data['gimbal_basis']
        if orient == 'VIEW':
            return self.rv3d.view_rotation.to_matrix()
        if orient == 'CURSOR':
            return self.scene.cursor.matrix.to_quaternion().to_matrix()
        if orient == 'CUSTOM' and self.custom_basis is not None:
            return self.custom_basis
        return Matrix.Identity(3)

    def axis_for(self, data, i):
        axis = Vector(tuple(float(j == i) for j in range(3)))
        return (self.orientation_basis(data) @ axis).normalized()

    def world_axis(self, i):
        # Shared R/S pivots use a common orientation for coherent group
        # movement. Individual origins keep each bone's own local axes.
        name = (self.active_gesture_bone if self.kind in 'RS' and
                self.pivot_mode != 'INDIVIDUAL_ORIGINS' else self.bone.name)
        return self.axis_for(self.gesture[name], i)

    def compute(self):
        d = self.last - self.start
        speed = 0.1 if self.fine else 1.0
        d *= speed
        n = None
        try:
            if self.numeric:
                n = float(self.numeric)
        except ValueError:
            pass
        axis = self.world_axis(self.axis) if self.axis is not None else None
        if self.kind == 'G':
            a = view3d_utils.region_2d_to_location_3d(self.region, self.rv3d, self.start, self.pivot)
            b = view3d_utils.region_2d_to_location_3d(self.region, self.rv3d, self.start + d, self.pivot)
            world_delta = b - a
            if axis is not None and self.plane:
                world_delta -= axis * world_delta.dot(axis)
                if n is not None:
                    if world_delta.length < EPS:
                        world_delta = self.world_axis((self.axis + 1) % 3)
                    world_delta = world_delta.normalized() * n
            elif axis is not None:
                screen_origin = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, self.pivot)
                screen_end = view3d_utils.location_3d_to_region_2d(self.region, self.rv3d, self.pivot + axis)
                screen_axis = (screen_end - screen_origin) if screen_origin is not None and screen_end is not None else Vector((0, 0))
                amount = n if n is not None else (d.dot(screen_axis) / screen_axis.length_squared if screen_axis.length > 1.0 else d.x * 0.01)
                if self.ctrl and n is None:
                    step = 0.1 if self.fine else 1.0
                    amount = round(amount / step) * step
                world_delta = axis * amount
            elif n is not None:
                world_delta = (world_delta.normalized() if world_delta.length > EPS else self.view_right) * n
            if self.ctrl and n is None and (axis is None or self.plane):
                step = 0.1 if self.fine else 1.0
                world_delta = Vector(tuple(round(v / step) * step for v in world_delta))
                if axis is not None:
                    world_delta -= axis * world_delta.dot(axis)
            delta = self.world_to_channel @ world_delta
            for i, locked in enumerate(self.bone.lock_location):
                if locked:
                    delta[i] = 0
            return self.base + delta
        if self.kind == 'R':
            inv = self.channel_rotation.inverted()
            if self.trackball:
                dx, dy = self.track_motion
                right = (inv @ self.view_right).normalized()
                up = (inv @ self.view_up).normalized()
                delta = Quaternion(up, dx * 0.01) @ Quaternion(right, -dy * 0.01)
                return delta @ self.rotation_base
            world_axis = self.view_axis if axis is None else axis
            sign = -1.0 if world_axis.dot(self.view_axis) < 0 else 1.0
            angle = math.radians(n) if n is not None else self.rotation_angle * sign
            if self.ctrl and n is None:
                step = math.radians(1 if self.fine else 5)
                angle = round(angle / step) * step
            return Quaternion((inv @ world_axis).normalized(), angle) @ self.rotation_base
        # Scale from radial mouse distance to the projected pivot, not horizontal drag.
        start = self.start - self.scale_pivot
        end = start + d
        if start.length > 4:
            factor = end.length / start.length * (-1 if start.dot(end) < 0 else 1)
        else:
            factor = 1 + d.x * 0.008
        if n is not None:
            factor = n
        elif self.ctrl:
            step = 0.01 if self.fine else 0.1
            factor = round(factor / step) * step
        self.gesture_scale_factor = factor
        if axis is None:
            weights = (1.0, 1.0, 1.0)
        elif self.orientation == 'LOCAL' and self.pivot_mode == 'INDIVIDUAL_ORIGINS':
            weights = tuple(float((i != self.axis) if self.plane else (i == self.axis)) for i in range(3))
        else:
            # A world-axis scale can introduce shear on a rotated bone. The
            # diagonal projection is the channel-scale approximation, no shear.
            v = self.local_to_world.inverted() @ axis
            weights = tuple(1 - x*x if self.plane else x*x for x in v)
        result = self.base.copy()
        for i in range(3):
            if not self.bone.lock_scale[i]:
                result[i] *= 1 + (factor - 1) * weights[i]
        return result

    @staticmethod
    def region_contains(region, event):
        return (region.width > 1 and region.height > 1
                and region.x <= event.mouse_x < region.x + region.width
                and region.y <= event.mouse_y < region.y + region.height)

    def inside_viewport(self, event):
        # Window-space coordinates, not event.mouse_region_*: a modal
        # operator can retain the region where it was invoked.
        # Always exclude headers, tool headers, sidebars, asset shelves,
        # and any other visible non-WINDOW region, including overlaps.
        regions = list(self.area.regions)
        if any(r.type != 'WINDOW' and self.region_contains(r, event)
               for r in regions):
            return False
        return self.region_contains(self.region, event)

    def sync_external_selection(self, context, prepare=False):
        if not self.external_selection_dirty and not prepare:
            return
        with context.temp_override(window=self.window, area=self.area, region=self.region):
            selected, active = self.selection(context)
        self.sync_selection(selected, active, prepare=prepare)
        self.external_selection_dirty = False

    def gesture_event(self, context, event):
        """Only called during an active G/R/S gesture."""
        if event.type.startswith('TIMER'):
            return {'RUNNING_MODAL', 'PASS_THROUGH'}
        if not self.inside_viewport(event):
            # Release the gesture before UI input. Do not retain a modal
            # handler when the mouse leaves the actual 3D drawing region.
            self.commit_gesture()
            return {'FINISHED', 'PASS_THROUGH'}
        if event.type == 'WINDOW_DEACTIVATE':
            self.commit_gesture()
            return {'FINISHED', 'PASS_THROUGH'}
        if event.type == 'Z' and event.ctrl and not (event.alt or event.oskey):
            if event.value == 'PRESS' and not getattr(event, 'is_repeat', False):
                self.undo_redo(redo=bool(event.shift))
                return {'FINISHED'}
            return {'RUNNING_MODAL', 'PASS_THROUGH'}
        if event.type not in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            item = navigation_item(context.window_manager, event)
            if event.type in WHEEL_STEPS and event.value != 'RELEASE':
                self.wheel_zoom(context, event, item)
                return {'FINISHED'}
            if item is not None or event.type in NAV_EVENTS or event.type.startswith('NDOF'):
                # Let Blender's keymap launch native orbit/pan etc. No nested
                # modal handler and no manual navigation while idle.
                self.commit_gesture()
                return {'FINISHED', 'PASS_THROUGH'}
        if event.value == 'PRESS':
            if event.type in {'ESC', 'RIGHTMOUSE'}:
                self.cancel_gesture()
                return {'FINISHED'}
            if event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}:
                self.commit_gesture()
                return {'FINISHED'}
            if event.type in {'G', 'R', 'S'} and not (event.alt or event.ctrl or event.oskey):
                if event.type == 'R' and self.kind == 'R':
                    self.toggle_trackball(event)
                elif event.type != self.kind:
                    if event.type != 'R' or self.rotation_allowed():
                        self.begin(event.type, event)
                return {'RUNNING_MODAL'}
            if event.type == 'SPACE' and not (event.ctrl or event.alt or event.shift or event.oskey):
                self.toggle_playback(context)
                return {'FINISHED'}
            if self.kind and event.type in {'X', 'Y', 'Z'}:
                i = AXES.index(event.type)
                if self.kind == 'R' and self.trackball:
                    self.trackball = False
                    self.reset_rotation_input(event)
                plane = bool(event.shift and self.kind != 'R')
                self.axis, self.orientation, self.plane = next_axis_constraint(
                    self.axis, self.plane, self.orientation, self.default_orientation, i, plane)
                self.fine = False  # Shift+axis means plane lock, not precision.
                self.apply_gesture()
                return {'RUNNING_MODAL'}
            if self.kind and event.type == 'BACK_SPACE':
                self.numeric = self.numeric[:-1]
                self.apply_gesture()
                return {'RUNNING_MODAL'}
            if self.kind and not (self.kind == 'R' and self.trackball) and event.ascii and event.ascii in '0123456789.-':
                c = event.ascii
                if c.isdigit() or (c == '.' and '.' not in self.numeric) or (c == '-' and not self.numeric):
                    self.numeric += c
                    self.apply_gesture()
                return {'RUNNING_MODAL'}
        if self.kind and event.type in {'LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'}:
            self.ctrl, self.fine = event.ctrl, event.shift
            self.apply_gesture()
            return {'RUNNING_MODAL'}
        if self.kind and event.type == 'MOUSEMOVE':
            self.update_mouse(event)
            return {'RUNNING_MODAL'}
        return {'RUNNING_MODAL', 'PASS_THROUGH'}

    def rotation_allowed(self):
        if any(any(pb.lock_rotation) or (pb.rotation_mode == 'QUATERNION' and pb.lock_rotations_4d and pb.lock_rotation_w)
               for pb in (self.target(name) for name in self.selected_names)):
            self.report({'WARNING'}, 'Rotation with locked axes is not supported in this version.')
            return False
        return True

    def draw_axis_guides(self, context, shader, width, height):
        # Only draw during a constrained transform. Use the active bone's
        # captured orientation, not the last bone visited in a multi-edit.
        if not self.kind or self.axis is None:
            return
        active = self.gesture.get(self.active_gesture_bone)
        if active is None:
            return
        axes = [i for i in range(3) if i != self.axis] if self.plane else [self.axis]
        matrix = self.rv3d.perspective_matrix
        pivot = self.pivot
        origin = matrix @ Vector((*pivot, 1.0))
        fallback = ((0.95, 0.20, 0.24), (0.35, 0.85, 0.22), (0.25, 0.53, 1.0))
        gpu.state.blend_set('ALPHA')
        try:
            shader.bind()
            for i in axes:
                axis = self.axis_for(active, i)
                direction = matrix @ Vector((*axis, 0.0))
                points = clip_axis_line(origin, direction, width, height)
                if points is None:
                    continue
                a, b = (Vector(p) for p in points)
                delta = (b - a).normalized()
                # Pixel-space quad keeps line thickness consistent when zooming.
                normal = Vector((-delta.y, delta.x)) * 0.8
                verts = (tuple(a + normal), tuple(a - normal),
                         tuple(b + normal), tuple(b - normal))
                try:
                    ui = context.preferences.themes[0].user_interface
                    rgb = tuple(getattr(ui, 'axis_' + AXES[i].lower()))[:3]
                except (AttributeError, IndexError, TypeError):
                    rgb = fallback[i]
                shader.uniform_float('color', (*rgb, 0.95))
                batch_for_shader(shader, 'TRIS', {'pos': verts},
                                 indices=((0, 1, 2), (2, 1, 3))).draw(shader)
        finally:
            gpu.state.blend_set('NONE')

    def update_draw_handler(self):
        # The mode treatment stays active between gestures.
        wanted = self.kind is not None or self.mode_visuals
        if wanted and self._draw_handle is None:
            self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
                self.draw_overlay, (), 'WINDOW', 'POST_PIXEL')
        elif not wanted and self._draw_handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None
        self.area.tag_redraw()

    def draw_overlay(self):
        context = bpy.context
        if context.area != self.area or context.region != self.region:
            return
        # This HUD must never write to the depth buffer or leak state into
        # Blender's own viewport rendering / picking.
        blend = gpu.state.blend_get()
        depth_test = gpu.state.depth_test_get()
        depth_mask = gpu.state.depth_mask_get()
        try:
            gpu.state.depth_test_set('NONE')
            gpu.state.depth_mask_set(False)
            self.draw_overlay_contents(context)
        finally:
            gpu.state.depth_mask_set(depth_mask)
            gpu.state.depth_test_set(depth_test)
            gpu.state.blend_set(blend)

    def draw_overlay_contents(self, context):
        w, h = self.region.width, self.region.height
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        if self.mode_visuals:
            gpu.state.blend_set('ALPHA')
            try:
                batch = batch_for_shader(shader, 'TRI_FAN', {"pos": ((0, 0), (w, 0), (w, h), (0, h))})
                shader.bind()
                shader.uniform_float('color', (0.012, 0.024, 0.065, 0.11))
                batch.draw(shader)
            finally:
                gpu.state.blend_set('NONE')
        self.draw_axis_guides(context, shader, w, h)
        # Quiet mode label at bottom left, separate from the orange status.
        mode_text = 'Animation Offset Mode'
        blf.size(0, 12)
        mode_w, _ = blf.dimensions(0, mode_text)
        if w >= mode_w + 24 and h >= 52:
            blf.color(0, 0.82, 0.87, 0.94, 0.85)
            blf.position(0, 16, 10, 0)
            blf.draw(0, mode_text)
        # Show only transient transform status, clear of Blender's HUD.
        if self.kind:
            text = {'G': 'Grab', 'R': 'Rotate', 'S': 'Scale'}[self.kind]
            text += ' | ' + ('Trackball' if self.kind == 'R' and self.trackball else ((self.custom_name if self.orientation == 'CUSTOM' else self.orientation.title()) + ' ' + ('plane excluding ' if self.plane else '') + AXES[self.axis] if self.axis is not None else 'Free'))
            if self.numeric:
                text += ' | ' + self.numeric
            blf.size(0, 14)
            tw, _ = blf.dimensions(0, text)
            blf.color(0, 1.0, 0.8, 0.4, 1.0)
            status_y = 28
            if status_y + 18 <= h and tw <= w - 8:
                blf.position(0, (w-tw)/2, status_y, 0)
                blf.draw(0, text)
        if self.kind == 'R' and not self.trackball:
            a, b = self.screen_pivot, self.last
            # A visible pivot guide makes angular mouse input easy to understand.
            direction = b - a
            length = direction.length
            if length > 1:
                direction.normalize()
                segments = []
                for i in range(0, int(min(length, 5000)), 12):
                    segments.extend((tuple(a + direction * i), tuple(a + direction * min(i + 6, length))))
                gpu.state.blend_set('ALPHA')
                try:
                    batch = batch_for_shader(shader, 'LINES', {'pos': segments})
                    shader.bind()
                    shader.uniform_float('color', (1.0, 0.8, 0.4, 0.8))
                    batch.draw(shader)
                finally:
                    gpu.state.blend_set('NONE')

    def enter_mode_appearance(self):
        """A temporary viewport treatment; never modify the scene's World."""
        space = self.area.spaces.active
        shading = space.shading
        self._viewport_appearance = (space, shading.background_type,
                                     tuple(shading.background_color))
        shading.background_type = 'VIEWPORT'
        shading.background_color = (0.018, 0.024, 0.038)
        self.mode_visuals = True

    def restore_mode_appearance(self):
        self.mode_visuals = False
        saved = getattr(self, '_viewport_appearance', None)
        self._viewport_appearance = None
        if saved is not None:
            space, background_type, color = saved
            try:
                space.shading.background_type = background_type
                space.shading.background_color = color
            except (ReferenceError, AttributeError):
                pass

    def cleanup(self):
        global _ACTIVE
        self.restore_filters()
        if hasattr(self, "native_auto_key"):
            self.scene.tool_settings.use_keyframe_insert_auto = self.native_auto_key
        self.restore_mode_appearance()
        if getattr(self, '_draw_handle', None) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None
        if _ACTIVE is self:
            _ACTIVE = None
        if getattr(self, 'area', None) is not None:
            try:
                self.area.tag_redraw()
            except ReferenceError:
                pass

    def finish(self, cancel):
        try:
            # Stop before restoring the entry frame or committing the Action.
            # A failure to stop playback must not prevent restoring the keys.
            try:
                if self.window.screen.is_animation_playing and self.area.type == 'VIEW_3D':
                    self.stop_playback(bpy.context)
            except (RuntimeError, TypeError, AttributeError, ReferenceError) as exc:
                self.report({'WARNING'}, f"Could not stop playback: {exc}")
            if not cancel:
                self.clear_pending()
                self.sync_playback_frame()
                self.sync_native_edits(flush=True)
            if cancel:
                for state in self.states.values():
                    for group in state['groups'].values():
                        group.restore()
                self.action.update_tag()
                self.obj.update_tag()
                self.scene.frame_set(self.entry_frame, subframe=self.entry_subframe)
        except Exception as exc:
            self.report({'ERROR'}, f"Could not fully restore animation: {exc}. Check the Action before saving.")
        finally:
            try:
                for state in self.states.values():
                    state['native'].remove()
                    for group in state['groups'].values():
                        for fc in group.curves:
                            if fc is not None:
                                fc.lock = False
                self.action.update_tag()
                self.obj.update_tag()
            except Exception as exc:
                self.report({'ERROR'}, f'Could not remove temporary channels: {exc}')
            if cancel and hasattr(self, 'source_action'):
                ad = self.obj.animation_data
                if ad and ad.action == self.action:
                    ad.action = self.source_action
                    if self.source_slot is not None:
                        ad.action_slot = self.source_slot
                    self.scene.frame_set(self.entry_frame, subframe=self.entry_subframe)
            self.cleanup()
        return {'CANCELLED'} if cancel else {'FINISHED'}


def session_in_context(context):
    s = _ACTIVE
    if s is None or not s.valid():
        return None
    if (context.window != s.window or context.area != s.area
            or context.region != s.region or context.mode != s.start_mode
            or context.object != s.obj):
        return None
    return s


def session_tick():
    s = _ACTIVE
    if s is None:
        return None
    if not s.valid():
        # File/Action/workspace changed. Do not write stale RNA references.
        try:
            if s.action is not None and s.obj is not None:
                s.finish(cancel=True)
            else:
                s.cleanup()
        except (ReferenceError, RuntimeError, AttributeError):
            s.cleanup()
        return None
    try:
        s.sync_offset_filters()
        if s.kind is None:
            offset_native.sync(s)
            s.sync_playback_frame()
            s.sync_native_edits()
            # Do not poll or switch selection while idle. The live Blender
            # selection is read synchronously when an offset command starts.
    except (ReferenceError, RuntimeError, AttributeError) as exc:
        print('Animation Transform: session synchronization stopped:', exc)
        if s.valid():
            s.finish(cancel=True)
        else:
            s.cleanup()
        return None
    return 0.15


class BOBRIG_OT_AnimationOffset(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset'
    bl_label = 'Offset Animation'
    bl_description = 'Edit object or pose offsets without locking Blender UI'

    @classmethod
    def poll(cls, context):
        return (_ACTIVE is None and context.area is not None
                and context.area.type == 'VIEW_3D' and context.object is not None and context.object.is_editable
                and (context.mode == 'POSE' or
                     (context.mode == 'OBJECT' and context.object.select_get()
                      and len(context.selected_objects) == 1
                      and context.object.animation_data is not None
                      and context.object.animation_data.action is not None)))

    def execute(self, context):
        s = AnimationSession()
        s.reporter = self.report
        try:
            result = s.start(context)
            if 'FINISHED' in result and not bpy.app.timers.is_registered(session_tick):
                bpy.app.timers.register(session_tick, first_interval=0.15)
            return result
        finally:
            s.reporter = None


class BOBRIG_OT_OffsetShortcut(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset_shortcut'
    bl_label = 'Animation Offset Shortcut'
    bl_options = {'INTERNAL'}
    command: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        s = session_in_context(context)
        return s is not None and s.kind is None

    def invoke(self, context, event):
        s = session_in_context(context)
        if s is None or s.kind is not None or not s.inside_viewport(event):
            return {'PASS_THROUGH'}
        if self.command == 'INSERT' and getattr(event, 'is_repeat', False):
            return {'FINISHED'}
        self.session = s
        s.reporter = self.report
        try:
            s.sync_playback_frame()
            s.sync_native_edits(flush=True)
            cmd = self.command
            s.external_selection_dirty = True
            prepare = cmd in {'G', 'R', 'S', 'KEY_MENU', 'INSERT', 'RESET_G', 'RESET_R', 'RESET_S'}
            s.sync_external_selection(context, prepare=prepare)
            if cmd == 'PLAY':
                s.toggle_playback(context)
            elif cmd in {'APPLY', 'CANCEL'}:
                s.finish(cancel=(cmd == 'CANCEL'))
                if cmd == 'APPLY':
                    push_undo()
            elif cmd in {'UNDO', 'REDO'}:
                s.stop_playback(context)
                s.undo_redo(redo=(cmd == 'REDO'))
            else:
                if not s.has_selection:
                    self.report({'INFO'}, 'Select the session object or a pose bone first.')
                    return {'FINISHED'}
                s.stop_playback(context)
                if cmd in 'GRS' and len(cmd) == 1:
                    if cmd == 'R' and not s.rotation_allowed():
                        return {'FINISHED'}
                    s.begin(cmd, event)
                    context.window_manager.modal_handler_add(self)
                    return {'RUNNING_MODAL'}
                if cmd.startswith('RESET_'):
                    s.reset_selected(cmd[-1])
                elif cmd == 'KEY_MENU':
                    bpy.ops.wm.call_menu(name='BOBRIG_MT_OffsetInsertKey')
                elif cmd == 'INSERT':
                    s.insert_offsets()
                elif cmd == 'DELETE':
                    s.delete_offsets()
            return {'FINISHED'}
        except Exception as exc:
            self.report({'ERROR'}, f'Animation Transform: {exc}')
            s.finish(cancel=True)
            return {'CANCELLED'}
        finally:
            s.reporter = None

    def modal(self, context, event):
        s = self.session
        if _ACTIVE is not s or not s.valid() or s.kind is None:
            return {'CANCELLED', 'PASS_THROUGH'}
        s.reporter = self.report
        try:
            return s.gesture_event(context, event)
        except Exception as exc:
            self.report({'ERROR'}, f'Animation Transform: {exc}')
            s.finish(cancel=True)
            return {'CANCELLED'}
        finally:
            s.reporter = None

    def cancel(self, context):
        s = getattr(self, 'session', None)
        if s is not None and s is _ACTIVE and s.valid():
            s.cancel_gesture()


def push_undo():
    try:
        if bpy.ops.ed.undo_push.poll():
            bpy.ops.ed.undo_push(message='Animation Transform Offsets')
    except RuntimeError as exc:
        print('Animation Transform: could not push Blender undo:', exc)


class BOBRIG_OT_OffsetInsertChannels(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset_insert_channels'
    bl_label = 'Insert Keyframe'
    bl_description = 'Key the selected offset channels at the current frame'
    channels: bpy.props.EnumProperty(items=[
        ('G', 'Location', ''), ('R', 'Rotation', ''), ('S', 'Scale', ''),
        ('GR', 'Location & Rotation', ''), ('GS', 'Location & Scale', ''),
        ('RS', 'Rotation & Scale', ''), ('GRS', 'Location, Rotation & Scale', '')])

    @classmethod
    def poll(cls, context):
        s = session_in_context(context)
        return s is not None and s.kind is None

    def execute(self, context):
        s = session_in_context(context)
        s.reporter = self.report
        try:
            s.stop_playback(context)
            s.sync_native_edits(flush=True)
            s.external_selection_dirty = True
            s.sync_external_selection(context, prepare=True)
            if not s.has_selection:
                self.report({'INFO'}, 'Select the session object or a pose bone first.')
                return {'CANCELLED'}
            s.insert_manual_offsets(self.channels)
            return {'FINISHED'}
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            s.finish(cancel=True)
            return {'CANCELLED'}
        finally:
            s.reporter = None


class BOBRIG_MT_OffsetInsertKey(bpy.types.Menu):
    bl_label = 'Insert Keyframe'
    def draw(self, context):
        for channels, label in [('G', 'Location'), ('R', 'Rotation'), ('S', 'Scale'),
                                ('GR', 'Location & Rotation'), ('GS', 'Location & Scale'),
                                ('RS', 'Rotation & Scale'), ('GRS', 'Location, Rotation & Scale')]:
            self.layout.operator('bobs_rig.animation_offset_insert_channels', text=label).channels = channels


class BOBRIG_OT_OffsetFinish(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset_finish'
    bl_label = 'Finish Animation Transform'
    discard: bpy.props.BoolProperty(default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _ACTIVE is not None and _ACTIVE.valid()

    def execute(self, context):
        s = _ACTIVE
        s.reporter = self.report
        try:
            s.commit_gesture()
            s.finish(cancel=self.discard)
            if not self.discard:
                push_undo()
            return {'FINISHED'}
        finally:
            s.reporter = None


class BOBRIG_OT_OffsetEditor(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset_editor'
    bl_label = 'Offset Editor Controls'
    bl_options = {'INTERNAL'}
    command: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        s = _ACTIVE
        return s is not None and s.valid() and context.window == s.window and context.area is not None

    def execute(self, context):
        s = _ACTIVE
        if self.command == 'FILTER':
            s.toggle_offset_filter()
        else:
            s.stop_playback(context)
            s.sync_native_edits(flush=True)
            s.undo_redo(redo=self.command == 'REDO')
        return {'FINISHED'}


class BOBRIG_OT_OffsetKey(bpy.types.Operator):
    bl_idname = 'bobs_rig.animation_offset_key'
    bl_label = 'Auto Key'
    bl_options = {'INTERNAL'}
    bl_description = 'Automatically insert offset keys for any bone you edit in this mode'

    @classmethod
    def poll(cls, context):
        s = _ACTIVE
        return (s is not None and s.valid() and context.window == s.window
                and context.area == s.area and context.mode == s.start_mode
                and context.object == s.obj and s.kind is None)

    def execute(self, context):
        s = _ACTIVE
        s.reporter = self.report
        try:
            s.stop_playback(context)
            s.sync_native_edits(flush=True)
            s.toggle_auto_key()
            return {'FINISHED'}
        except Exception as exc:
            self.report({'ERROR'}, f'Animation Transform: {exc}')
            s.finish(cancel=True)
            return {'CANCELLED'}
        finally:
            s.reporter = None



def draw_mode_header(self, context):
    s = _ACTIVE
    if s is not None and context.area == s.area and context.window == s.window:
        self.layout.label(text='Animation Transform', icon='ACTION')


_KEYMAPS = []


def register_keymaps():
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is None:
        return
    # Avoid duplicated keyboard bindings from earlier script reloads.
    for km in kc.keymaps:
        for kmi in list(km.keymap_items):
            if kmi.idname in {'bobs_rig.animation_offset_shortcut', 'bobs_rig.animation_offset_editor'}:
                km.keymap_items.remove(kmi)
    # These maps are WINDOW-region maps. Poll additionally restricts them to
    # the session's specific viewport and active target. Register in each
    # because native transform shortcuts can live in either keymap.
    for name, space in (('Object Mode', 'EMPTY'), ('Pose', 'EMPTY'), ('3D View', 'VIEW_3D')):
        km = kc.keymaps.new(name=name, space_type=space, region_type='WINDOW')
        def bind(key, command, **modifiers):
            kmi = km.keymap_items.new('bobs_rig.animation_offset_shortcut', key, 'PRESS', head=True, **modifiers)
            kmi.properties.command = command
            _KEYMAPS.append((km, kmi))
        for k in 'GRS':
            bind(k, k)
            bind(k, 'RESET_' + k, alt=True)
        for k, cmd in [('I', 'INSERT'), ('K', 'KEY_MENU'), ('DEL', 'DELETE'), ('SPACE', 'PLAY'),
                       ('RET', 'APPLY'), ('NUMPAD_ENTER', 'APPLY'), ('ESC', 'CANCEL')]:
            bind(k, cmd)
        bind('Z', 'UNDO', ctrl=True)
        bind('Z', 'REDO', ctrl=True, shift=True)
        # Frame stepping and keyframe jumping use Blender's own keymaps.
        # No mouse or selection keymaps: the active Blender tool owns all
        # click, drag, box, circle, lasso and modifier behavior.
    for name, space in (('Dopesheet', 'DOPESHEET_EDITOR'), ('Graph Editor', 'GRAPH_EDITOR')):
        km = kc.keymaps.new(name=name, space_type=space, region_type='WINDOW')
        for shift, cmd in ((False, 'UNDO'), (True, 'REDO')):
            kmi = km.keymap_items.new('bobs_rig.animation_offset_editor', 'Z', 'PRESS', head=True, ctrl=True, shift=shift)
            kmi.properties.command = cmd
            _KEYMAPS.append((km, kmi))


@persistent
def before_native_history(*args):
    # Global Blender undo/redo can invalidate all the RNA references cached
    # by the session. End the session before Blender replaces those objects.
    if _ACTIVE is not None:
        if _ACTIVE.valid():
            _ACTIVE.finish(cancel=True)
        else:
            _ACTIVE.cleanup()


@persistent
def before_save(*args):
    if _ACTIVE is not None and _ACTIVE.valid():
        _ACTIVE.commit_gesture()
        _ACTIVE.finish(cancel=False)


_CLASSES = (BOBRIG_OT_OffsetInsertChannels, BOBRIG_MT_OffsetInsertKey, BOBRIG_OT_AnimationOffset, BOBRIG_OT_OffsetShortcut, BOBRIG_OT_OffsetFinish, BOBRIG_OT_OffsetEditor, BOBRIG_OT_OffsetKey)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    register_keymaps()
    bpy.types.VIEW3D_HT_header.append(draw_mode_header)
    if before_save not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(before_save)
    for handler in (bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre, bpy.app.handlers.load_pre):
        if before_native_history not in handler:
            handler.append(before_native_history)


def unregister():
    if _ACTIVE is not None:
        if _ACTIVE.valid():
            _ACTIVE.finish(cancel=True)
        else:
            _ACTIVE.cleanup()
    if before_save in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(before_save)
    if bpy.app.timers.is_registered(session_tick):
        bpy.app.timers.unregister(session_tick)
    for handler in (bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre, bpy.app.handlers.load_pre):
        if before_native_history in handler:
            handler.remove(before_native_history)
    bpy.types.VIEW3D_HT_header.remove(draw_mode_header)
    for km, kmi in _KEYMAPS:
        try:
            km.keymap_items.remove(kmi)
        except (ReferenceError, RuntimeError):
            pass
    _KEYMAPS.clear()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)

def draw_controls(layout, context):
    if _ACTIVE is None:
        layout.operator(BOBRIG_OT_AnimationOffset.bl_idname, icon='ACTION')
        if context.mode != 'POSE':
            if context.object and context.object.type == 'ARMATURE':
                layout.label(text='Use Pose Mode for bones.')
            elif not BOBRIG_OT_AnimationOffset.poll(context):
                layout.label(text='Select one animated object.')
    else:
        row = layout.row(align=True)
        row.operator('bobs_rig.animation_offset_finish', text='Apply', icon='CHECKMARK').discard = False
        row.operator('bobs_rig.animation_offset_finish', text='Discard', icon='X').discard = True
        layout.operator('bobs_rig.animation_offset_editor', text='Show All Channels' if _ACTIVE.offsets_only else 'Show Offsets Only', icon='FILTER').command = 'FILTER'
        armed = _ACTIVE.auto_key_enabled
        layout.operator('bobs_rig.animation_offset_key', text='Auto Key',
                        icon='RADIOBUT_ON' if armed else 'RADIOBUT_OFF',
                        depress=armed)
