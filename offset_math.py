# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Viewport geometry and input helpers for animation offsets."""
import math
from bisect import bisect_right
EPS = 1e-7


WHEEL_STEPS = {'WHEELUPMOUSE': 1, 'WHEELINMOUSE': 1,
               'WHEELDOWNMOUSE': -1, 'WHEELOUTMOUSE': -1}


NAV_EVENTS = {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
              'WHEELINMOUSE', 'WHEELOUTMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM',
              'MOUSEROTATE', 'MOUSESMARTZOOM', 'HOME', 'NUMPAD_PERIOD',
              'NUMPAD_PLUS', 'NUMPAD_MINUS', 'NUMPAD_SLASH', 'ACCENT_GRAVE',
              *[f'NUMPAD_{i}' for i in range(10)]}


NAV_OPERATORS = {
    'view3d.rotate', 'view3d.move', 'view3d.zoom', 'view3d.dolly',
    'view3d.view_axis', 'view3d.view_camera', 'view3d.view_persportho',
    'view3d.view_orbit', 'view3d.view_pan', 'view3d.view_roll',
    'view3d.view_selected', 'view3d.view_all', 'view3d.localview',
    'view3d.zoom_camera_1_to_1', 'view3d.zoom_border',
    'view3d.fly', 'view3d.walk', 'view3d.navigate',
    'view3d.ndof_orbit', 'view3d.ndof_orbit_zoom', 'view3d.ndof_pan',
    'view3d.ndof_all', 'view3d.ndof_roll',
}


NAV_MENU_NAMES = {'VIEW3D_MT_view_pie', 'VIEW3D_MT_view_navigation'}


def is_navigation_item(item):
    if item.idname in NAV_OPERATORS:
        return True
    return (item.idname in {'wm.call_menu_pie', 'wm.call_menu'} and
            getattr(item.properties, 'name', '') in NAV_MENU_NAMES)


def matches_event(item, event):
    if not item.active or item.type != event.type:
        return False
    if item.value not in {'ANY', event.value}:
        return False
    # Let Blender resolve key-modifier and drag-direction bindings itself.
    if getattr(item, 'key_modifier', 'NONE') != 'NONE':
        return False
    direction = getattr(item, 'direction', 'ANY')
    if direction != 'ANY' and direction != getattr(event, 'direction', None):
        return False
    if getattr(item, 'any', False):
        return True
    return all(getattr(item, name, -1) == -1 or
               bool(getattr(item, name, False)) == bool(getattr(event, name, False))
               for name in ('shift', 'ctrl', 'alt', 'oskey'))


def navigation_item(wm, event):
    # The user keyconfig is Blender's merged effective keymap, including edits.
    # Do not fall back to the default for a shortcut the user has disabled.
    configs = wm.keyconfigs
    config = configs.user or configs.active or configs.default
    if config is None:
        return None
    for name in ('3D View', '3D View Generic', '3D View Global', 'Window'):
        km = config.keymaps.get(name)
        if km is None:
            continue
        for item in km.keymap_items:
            if is_navigation_item(item) and matches_event(item, event):
                return item
    return None


def mouse_angle_step(previous, current, pivot, deadzone=4.0):
    """Signed screen-space angular movement; radial movement is zero."""
    ax, ay = previous[0] - pivot[0], previous[1] - pivot[1]
    bx, by = current[0] - pivot[0], current[1] - pivot[1]
    if min(math.hypot(ax, ay), math.hypot(bx, by)) < deadzone:
        return 0.0
    cross = ax * by - ay * bx
    dot = ax * bx + ay * by
    # A straight mouse movement across the pivot is not a half-turn.
    if dot < 0 and abs(cross) / math.hypot(bx - ax, by - ay) < deadzone:
        return 0.0
    return math.atan2(cross, dot)


def offset_at(keys, frame, kind, fallback):
    if not keys:
        return fallback.copy()
    times = sorted(keys)
    j = bisect_right(times, frame)
    if j == 0:
        return keys[times[0]].copy()
    if j == len(times):
        return keys[times[-1]].copy()
    a, b = times[j - 1], times[j]
    t = (frame - a) / (b - a)
    return keys[a].slerp(keys[b], t) if kind == 'R' else keys[a].lerp(keys[b], t)


AXES = "XYZ"


def clip_axis_line(origin, direction, width, height):
    """Clip an infinite homogeneous line to the view frustum, then project.

    Clipping before division handles perspective, including a line passing
    behind the viewer, without arbitrarily chosen world-space endpoints.
    """
    lo, hi = -math.inf, math.inf
    for i in range(3):
        for sign in (-1, 1):
            a = origin[3] + sign * origin[i]
            b = direction[3] + sign * direction[i]
            if abs(b) < 1e-12:
                if a < 0:
                    return None
                continue
            t = -a / b
            if b > 0:
                lo = max(lo, t)
            else:
                hi = min(hi, t)
            if lo > hi:
                return None
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return None
    points = []
    for t in (lo, hi):
        v = [origin[i] + t * direction[i] for i in range(4)]
        if v[3] <= 1e-10:
            return None
        points.append(((v[0] / v[3] + 1) * width / 2,
                       (v[1] / v[3] + 1) * height / 2))
    if math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]) < 0.5:
        return None
    return points


def next_axis_constraint(axis, plane, orientation, default, new_axis, new_plane):
    """Blender's axis cycle: selected orientation, alternate, unconstrained."""
    if axis != new_axis or plane != new_plane:
        return new_axis, default, new_plane
    if orientation == default:
        return new_axis, 'LOCAL' if default == 'GLOBAL' else 'GLOBAL', new_plane
    return None, default, False


def pivot_coordinates(mode, points, active, cursor):
    """World-space pivot from pose-bone head positions."""
    if mode == 'CURSOR':
        return tuple(cursor)
    if mode in {'ACTIVE_ELEMENT', 'INDIVIDUAL_ORIGINS'} or not points:
        return tuple(active)
    if mode == 'BOUNDING_BOX_CENTER':
        return tuple((min(p[i] for p in points) + max(p[i] for p in points)) / 2 for i in range(3))
    return tuple(sum(p[i] for p in points) / len(points) for i in range(3))


def frame_id(x):
    # Blender stores keyframe coordinates as single precision floats.
    return float(x)
