# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Reversible animation-curve edits and native offset-key channels."""
import math
from mathutils import Vector, Quaternion, Euler
from bpy_extras import anim_utils
from .offset_math import EPS, AXES, frame_id, offset_at
def action_curves(ad):
    action = ad.action
    slot = getattr(ad, "action_slot", None)
    if slot is not None:
        bag = anim_utils.action_get_channelbag_for_slot(action, slot)
        if bag is not None:
            return bag.fcurves
    if hasattr(action, "fcurves"):
        return action.fcurves
    raise ValueError("The active Action has no editable channel bag for this target.")


def snapshot(fc):
    return {frame_id(k.co.x): (float(k.co.y), tuple(k.handle_left), tuple(k.handle_right))
            for k in fc.keyframe_points}


def set_point(k, value, original=None, multiplier=None):
    k.co.y = value
    if original is not None:
        old, left, right = original
        if multiplier is None:
            k.handle_left = (left[0], left[1] + value - old)
            k.handle_right = (right[0], right[1] + value - old)
        else:
            k.handle_left = (left[0], left[1] * multiplier)
            k.handle_right = (right[0], right[1] * multiplier)


class ChannelGroup:
    """Original values remain immutable; edits are written into the real F-Curves."""
    def __init__(self, collection, bone, prop, count, bone_frames):
        self.collection = collection
        self.bone = bone
        self.prop = prop
        self.path = prop if bone == bone.id_data else bone.path_from_id(prop)
        self.count = count
        self.defaults = tuple(getattr(bone, prop))
        self.original = [collection.find(self.path, index=i) for i in range(count)]
        self.curves = self.original.copy()
        self.saved = [snapshot(fc) if fc is not None else {} for fc in self.original]
        self.frames = sorted({f for s in self.saved for f in s} or bone_frames)
        self.baseline = {
            f: tuple(float(fc.evaluate(f)) if fc is not None and len(fc.keyframe_points)
                     else self.defaults[i] for i, fc in enumerate(self.original))
            for f in self.frames
        }
        self.dirty = False

    def ensure_curve(self, i):
        if self.curves[i] is None:
            self.curves[i] = self.collection.new(self.path, index=i)
            self.curves[i].lock = True
        return self.curves[i]

    def write(self, i, values, multiplier=None):
        if not values:
            return
        # Mark before mutation so an exception can still be rolled back.
        self.dirty = True
        fc = self.ensure_curve(i)
        present = {frame_id(k.co.x) for k in fc.keyframe_points}
        for f, value in values.items():
            if f not in present:
                fc.keyframe_points.insert(f, value, options={'FAST'})
        for k in fc.keyframe_points:
            f = frame_id(k.co.x)
            if f in values:
                set_point(k, values[f], self.saved[i].get(f), multiplier)
        fc.update()

    def restore_unkeyed(self, i):
        # Removing an F-Curve does not necessarily reset its last evaluated pose value.
        if not self.saved[i]:
            getattr(self.bone, self.prop)[i] = self.defaults[i]

    def restore(self):
        if not self.dirty:
            return
        for i, fc in enumerate(self.curves):
            self.restore_unkeyed(i)
            if fc is None:
                continue
            if self.original[i] is None:
                self.collection.remove(fc)
                self.curves[i] = None
                continue
            old = self.saved[i]
            for j in range(len(fc.keyframe_points) - 1, -1, -1):
                k = fc.keyframe_points[j]
                if frame_id(k.co.x) not in old:
                    fc.keyframe_points.remove(k, fast=True)
            for k in fc.keyframe_points:
                f = frame_id(k.co.x)
                if f in old:
                    y, left, right = old[f]
                    k.co.y = y
                    k.handle_left = left
                    k.handle_right = right
            fc.update()
        self.dirty = False

    def affine(self, offsets, scale=False):
        identity = 1.0 if scale else 0.0
        for i, amount in enumerate(offsets):
            old = self.saved[i]
            # Don't add an unanimated component for a neutral offset.
            if not old and abs(amount - identity) < EPS:
                if self.original[i] is None and self.curves[i] is not None:
                    self.collection.remove(self.curves[i])
                    self.curves[i] = None
                elif self.curves[i] is not None and len(self.curves[i].keyframe_points):
                    self.curves[i].keyframe_points.clear()
                    self.curves[i].update()
                self.restore_unkeyed(i)
                continue
            frames = old.keys() if old else self.frames
            vals = {}
            for f in frames:
                original = old[f][0] if old else self.baseline[f][i]
                vals[f] = original * amount if scale else original + amount
            self.write(i, vals, amount if scale else None)

    def varying(self, keys, kind, mode, neutral, evaluator=None):
        # Restore the source curves before sampling any newly inserted times.
        # All edits are rebuilt from the immutable session snapshot.
        self.restore()
        times = sorted(set(self.frames) | set(keys))
        # Native Graph Editor easing may change motion even when endpoint values
        # match. Sample intermediate frames in the offset span for the baked preview.
        extra = set()
        if evaluator is not None and len(keys) > 1:
            lo, hi = math.ceil(min(keys)), math.floor(max(keys))
            step = max(1, math.ceil(max(0, hi-lo+1)/2000))
            extra = set(range(lo, hi+1, step))
            times = sorted(set(times) | extra)
        cache = {}
        def at(f):
            if f not in cache:
                cache[f] = evaluator(f) if evaluator is not None else offset_at(keys, f, kind, neutral)
            return cache[f]
        def original(i, f):
            fc = self.original[i]
            return float(fc.evaluate(f)) if fc is not None and self.saved[i] else self.defaults[i]
        offsets = {f: at(f) for f in times}
        if kind == 'R':
            vals = [dict() for _ in range(self.count)]
            for f in times:
                raw = tuple(original(i, f) for i in range(self.count))
                delta = offsets[f]
                if mode == 'QUATERNION':
                    q = Quaternion(raw)
                    if q.magnitude < EPS:
                        q = Quaternion()
                    q.normalize()
                    out = delta @ q
                    if out.dot(q) < 0:
                        out.negate()
                else:
                    e = Euler(raw, mode)
                    out = (delta @ e.to_quaternion()).to_euler(mode, e)
                for i in range(self.count):
                    vals[i][f] = out[i]
            for i in range(self.count):
                self.write(i, vals[i])
            return
        scale = kind == 'S'
        identity = 1.0 if scale else 0.0
        # Sample ALL original channels before mutating any of them.
        pending = []
        for i in range(self.count):
            fs = sorted(set(self.saved[i]) | set(keys) | extra) if self.saved[i] else times
            vals = {f: original(i, f) * at(f)[i] if scale else original(i, f) + at(f)[i] for f in fs}
            pending.append((i, vals))
        for i, vals in pending:
            self.write(i, vals)
            fc = self.curves[i]
            for k in fc.keyframe_points:
                old = self.saved[i].get(frame_id(k.co.x))
                if old is None:
                    continue
                _, left, right = old
                # Add or multiply the offset at each handle's own time.
                # Auto handles may be recomputed by Blender, so this is approximate.
                k.handle_left = (left[0], left[1] * at(left[0])[i] if scale else left[1] + at(left[0])[i])
                k.handle_right = (right[0], right[1] * at(right[0])[i] if scale else right[1] + at(right[0])[i])
            fc.update()

    def rotate(self, delta, mode):
        if abs(delta.angle) < EPS or abs(delta.angle - 2 * math.pi) < EPS:
            self.restore()
            return
        vals = [dict() for _ in range(self.count)]
        for f in self.frames:
            raw = self.baseline[f]
            if mode == 'QUATERNION':
                q = Quaternion(raw)
                if q.magnitude < EPS:
                    q = Quaternion()
                q.normalize()
                out = delta @ q
                if out.dot(q) < 0:
                    out.negate()
            else:
                e = Euler(raw, mode)
                out = (delta @ e.to_quaternion()).to_euler(mode, e)
            for i in range(self.count):
                vals[i][f] = out[i]
        for i in range(self.count):
            self.write(i, vals[i])


OFFSET_LABELS = {'G': 'Location', 'R': 'Rotation', 'S': 'Scale'}


OFFSET_PREFIX = 'BR Offset '


POINT_FIELDS = ('interpolation', 'easing', 'handle_left_type', 'handle_right_type',
                'type', 'amplitude', 'back', 'period')


class NativeOffsets:
    """Native editable offset curves; no dependency on the evaluated custom properties."""
    def __init__(self, bone, collection):
        self.bone = bone
        self.collection = collection
        self.names = {k: [OFFSET_PREFIX + OFFSET_LABELS[k] + ' ' + axis for axis in AXES] for k in 'GRS'}
        self.group = 'Animation Offsets | ' + bone.name
        self.created = set()
        # Never overwrite a real user custom property, or a stale offset session.
        for names in self.names.values():
            for name in names:
                if name in bone or collection.find(self.path(name), index=0) is not None:
                    raise ValueError('Existing animation offset channels found on this target; remove them or use a clean Action first.')

    def path(self, name):
        return ("" if self.bone == self.bone.id_data else self.bone.path_from_id()) + '["' + name + '"]'

    def curve(self, name):
        return self.collection.find(self.path(name), index=0)

    def create(self, name, value, frame):
        if name not in self.created:
            self.bone[name] = float(value)
            self.created.add(name)
        fc = self.curve(name)
        if fc is None:
            # ID-level insertion supplies the correct action slot and group in 4.4 and 5.x.
            self.bone[name] = float(value)
            if not self.bone.id_data.keyframe_insert(data_path=self.path(name), frame=frame, group=self.group):
                raise RuntimeError('Could not create native offset curve: ' + name)
            fc = self.curve(name)
            if fc is None:
                raise RuntimeError('Native offset curve was not created in the active slot.')
        return fc

    def components(self, kind, frame):
        vals = []
        for name in self.names[kind]:
            fc = self.curve(name)
            vals.append(float(fc.evaluate(frame)) if fc is not None and len(fc.keyframe_points) and not fc.mute
                        else (1.0 if kind == 'S' else 0.0))
        return vals

    def evaluate(self, kind, frame):
        vals = self.components(kind, frame)
        return Euler(tuple(math.radians(v) for v in vals), 'XYZ').to_quaternion() if kind == 'R' else Vector(vals)

    def evaluator(self, kind):
        # Resolve curve references once per rebuild rather than scanning the
        # whole Action for every sample and every Bezier handle.
        curves = [self.curve(name) for name in self.names[kind]]
        neutral = 1.0 if kind == 'S' else 0.0
        def at(frame):
            vals = [float(fc.evaluate(frame)) if fc is not None and len(fc.keyframe_points) and not fc.mute
                    else neutral for fc in curves]
            return Euler(tuple(math.radians(v) for v in vals), 'XYZ').to_quaternion() if kind == 'R' else Vector(vals)
        return at

    def times(self, kind):
        return {frame_id(p.co.x) for name in self.names[kind] for fc in [self.curve(name)] if fc is not None
                for p in fc.keyframe_points}

    def keyed_values(self, kind):
        at = self.evaluator(kind)
        return {f: at(f) for f in self.times(kind)}

    def key(self, kind, frame, value):
        if kind == 'R':
            ref = Euler(tuple(math.radians(v) for v in self.components(kind, frame)), 'XYZ')
            values = [math.degrees(v) for v in value.to_euler('XYZ', ref)]
        else:
            values = tuple(value)
        for name, v in zip(self.names[kind], values):
            fc = self.curve(name)
            existing = None if fc is None else next((p for p in fc.keyframe_points if abs(p.co.x-frame)<1e-5), None)
            if existing is not None:
                delta = v - existing.co.y
                existing.co.y = v
                existing.handle_left.y += delta
                existing.handle_right.y += delta
            else:
                fc = self.create(name, v, frame)
                existing = next((p for p in fc.keyframe_points if abs(p.co.x-frame)<1e-5), None)
                if existing is None:
                    existing = fc.keyframe_points.insert(frame, v, options={'FAST'})
                # New offset keys ease naturally by default; existing keys retain user edits.
                existing.interpolation = 'BEZIER'
                existing.handle_left_type = existing.handle_right_type = 'AUTO_CLAMPED'
            fc.update()

    def delete(self, kind, frame):
        for name in self.names[kind]:
            fc = self.curve(name)
            if fc is None:
                continue
            for i in reversed(range(len(fc.keyframe_points))):
                p = fc.keyframe_points[i]
                if abs(p.co.x-frame)<1e-5:
                    fc.keyframe_points.remove(p, fast=True)
            if not len(fc.keyframe_points):
                self.collection.remove(fc)
            else:
                fc.update()

    def snapshot(self):
        result = {}
        for kind, names in self.names.items():
            for name in names:
                fc = self.curve(name)
                if fc is None or not len(fc.keyframe_points):
                    continue
                points = tuple((tuple(p.co), tuple(p.handle_left), tuple(p.handle_right),
                                tuple(getattr(p, field) for field in POINT_FIELDS)) for p in fc.keyframe_points)
                result[name] = (fc.extrapolation, bool(fc.mute), points)
        return result

    def restore(self, data):
        for names in self.names.values():
            for name in names:
                fc = self.curve(name)
                if name not in data:
                    if fc is not None:
                        self.collection.remove(fc)
                    continue
                extrapolation, mute, points = data[name]
                if not points:
                    continue
                fc = self.create(name, points[0][0][1], points[0][0][0])
                fc.keyframe_points.clear()
                fc.extrapolation, fc.mute = extrapolation, mute
                for co, left, right, fields in points:
                    p = fc.keyframe_points.insert(*co, options={'FAST'})
                    for field, val in zip(POINT_FIELDS, fields):
                        setattr(p, field, val)
                    p.handle_left, p.handle_right = left, right
                fc.update()

    def remove(self):
        for name in list(self.created):
            fc = self.curve(name)
            if fc is not None:
                self.collection.remove(fc)
            if name in self.bone:
                del self.bone[name]
        self.created.clear()

