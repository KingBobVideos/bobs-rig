# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Bridge native Blender transform tools to an animation offset session."""
import bpy
from mathutils import Vector,Quaternion
from .offset_math import EPS

NATIVE_TRANSFORMS={'TRANSFORM_OT_translate','TRANSFORM_OT_rotate','TRANSFORM_OT_trackball','TRANSFORM_OT_resize'}

def channels(p):
    q=p.rotation_quaternion.copy() if p.rotation_mode=='QUATERNION' else p.rotation_euler.to_quaternion()
    return p.location.copy(),q,p.scale.copy()

def latest_transform():
    ops=bpy.context.window_manager.operators
    op=ops[-1] if ops else None
    return (op.as_pointer(),op.bl_idname) if op else (0,'')

def capture(s):
    s.native_pose={p.name:channels(p) for p in ([s.obj] if s.object_mode else s.obj.pose.bones)}
    s.native_pose_time=(s.scene.frame_current,s.scene.frame_subframe)
    s.native_last_operator=latest_transform()[0]

def changed(before,after):
    return ((before[0]-after[0]).length>1e-6 or
            before[1].rotation_difference(after[1]).angle>1e-5 or
            (before[2]-after[2]).length>1e-6)

def sync(s):
    """Observe transforms without intercepting mouse selection or navigation."""
    if not hasattr(s,'native_pose'):
        capture(s)
    if s.kind is not None or s.window.screen.is_animation_playing:
        return
    now=(s.scene.frame_current,s.scene.frame_subframe)
    if now!=s.native_pose_time:
        capture(s)
        return
    modal=any(op.bl_idname in NATIVE_TRANSFORMS for op in s.window.modal_operators)
    last,idname=latest_transform()
    finished=last!=s.native_last_operator and idname in NATIVE_TRANSFORMS
    transaction=getattr(s,'native_transform',None)
    if transaction is None and not modal and not finished:
        capture(s)
        return
    if transaction is None:
        if s.object_mode:
            selected,active=s.selection(bpy.context)
        else:
            selected=[p for p in s.obj.pose.bones if p.select]
            active=s.obj.pose.bones.get(s.obj.data.bones.active.name) if s.obj.data.bones.active else None
        observed={p.name:channels(p) for p in selected}
        originals={n:s.native_pose.get(n,values) for n,values in observed.items()}
        if not any(changed(originals[n],v) for n,v in observed.items()):
            # Keep the pre-drag snapshot until the native transform changes it.
            if not modal:capture(s)
            return
        # Defaults for formerly unanimated channels must come from before the drag.
        for p in selected:
            loc,q,scale=originals[p.name];p.location=loc;p.scale=scale
            if p.rotation_mode=='QUATERNION':p.rotation_quaternion=q
            else:p.rotation_euler=q.to_euler(p.rotation_mode,p.rotation_euler)
        s.sync_selection(selected,active,prepare=True)
        names=list(s.selected_names)
        transaction={'names':names,'pose':originals,'before':s.capture_history(names),
                     'offsets':{n:{k:v.copy() for k,v in s.states[n]['offsets'].items()} for n in names},
                     'last':None}
        s.native_transform=transaction
    else:
        observed={n:channels(s.target(n)) for n in transaction['names']}
    if not modal and all(not changed(transaction['pose'][n],observed[n]) for n in transaction['names']):
        s.restore_history(transaction['before'])
        s.native_transform=None
        capture(s)
        return
    signature=tuple((n,tuple(loc),tuple(q),tuple(scale)) for n,(loc,q,scale) in observed.items())
    if signature!=transaction['last']:
        active=s.bone.name if s.bone else None
        try:
            for name in transaction['names']:
                s.bind_name(name)
                loc,q,scale=observed[name];oldloc,oldq,oldscale=transaction['pose'][name]
                offsets=transaction['offsets'][name]
                if (loc-oldloc).length>1e-6:
                    s.apply('G',offsets['G']+loc-oldloc,refresh=False)
                if oldq.rotation_difference(q).angle>1e-5:
                    s.apply('R',q@oldq.inverted()@offsets['R'],refresh=False)
                if (scale-oldscale).length>1e-6:
                    s.apply('S',Vector(tuple(offsets['S'][i]*scale[i]/oldscale[i]
                                             if abs(oldscale[i])>EPS else offsets['S'][i] for i in range(3))),refresh=False)
        finally:
            if active:s.bind_name(active)
        s.refresh()
        transaction['last']=signature
    if not modal:
        s.record_history(transaction['before'],'Viewport transform offset')
        s.native_transform=None
        capture(s)
