# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Sample source animation with the control rig muted, then key matched controls."""
import bpy,json,math
from .rig import require_offset_finished
from mathutils import Matrix,Vector

def animation_range(a):
 ranges=[]
 ad=a.animation_data
 if ad and ad.action:
  ranges.append(tuple(ad.action.frame_range))
 if ad:
  ranges += [(strip.frame_start,strip.frame_end) for track in ad.nla_tracks if not track.mute for strip in track.strips if not strip.mute]
 if not ranges:raise ValueError('No animation found. Add or select the character animation first.')
 return math.floor(min(r[0] for r in ranges)),math.ceil(max(r[1] for r in ranges))

def match_animation(a,start=None,end=None):
 require_offset_finished(a)
 if start is None or end is None:start,end=animation_range(a)
 if end<start:raise ValueError('End frame must be at or after Start.')
 state=json.loads(a.data['bobs_rig_state']);scene=bpy.context.scene
 frame,subframe=scene.frame_current,scene.frame_subframe
 original_action=a.animation_data.action if a.animation_data else None
 original_slot=a.animation_data.action_slot if a.animation_data else None
 controls={}
 for side,m in state['mapping'].items():
  for role,prefix in [('foot','IK_Foot.'),('hand','HandIK.')]:
   if m[role] in a.pose.bones and prefix+side in a.pose.bones:controls[prefix+side]=m[role]
 solvers=set()
 for side,m in state['mapping'].items():
  for role in ('thigh','shin','foot','upper_arm','forearm','hand'):
   name='MCH_StretchSolve_'+m[role]
   if name in a.pose.bones:controls[name]=m[role];solvers.add(name)
 if not controls:raise ValueError('No matching rig controls were found.')
 # Mute every arm/leg IK solver, including generated proxy chains. Muting
 # constraints overrides animated influence sliders without touching their keys.
 source_names=set(state['original_bones']) | solvers
 constraints=[(c,c.mute) for p in a.pose.bones for c in p.constraints
              if c.type=='IK' or (p.name in source_names and c.name.startswith('BR |')
                  and c.name not in ('BR | Target Spine','BR | Target Head'))]
 bases={n:a.pose.bones[n].matrix_basis.copy() for n in controls}
 samples=[];new_action=None
 try:
  for c,_ in constraints:c.mute=True
  a.update_tag();bpy.context.view_layer.update()
  # Capture the whole source range before writing any control keys.
  for f in range(start,end+1):
   scene.frame_set(f);bpy.context.view_layer.update()
   row={}
   for control,source in controls.items():
    p=a.pose.bones[source];delta=p.matrix@p.bone.matrix_local.inverted()
    row[control]=p.matrix.copy() if control in solvers else Matrix.LocRotScale(p.head,delta.to_quaternion()@a.data.bones[control].matrix_local.to_quaternion(),delta.to_scale())
   samples.append((f,row))
  a.animation_data_create()
  if original_action:
   new_action=original_action.copy();new_action.name=original_action.name+' | Matched Controls';original_action.use_fake_user=True
   a.animation_data.action=new_action
   if original_slot:a.animation_data.action_slot=new_action.slots[original_slot.identifier]
  else:
   new_action=bpy.data.actions.new(a.name+' | Matched Controls');a.animation_data.action=new_action
  previous={}
  for f,row in samples:
   scene.frame_set(f)
   for name,matrix in row.items():
    p=a.pose.bones[name];p.matrix=matrix
    bpy.context.view_layer.update()
    if p.rotation_mode=='QUATERNION':
     q=p.rotation_quaternion.copy()
     if name in previous and q.dot(previous[name])<0:q.negate();p.rotation_quaternion=q
     previous[name]=q;rotation='rotation_quaternion'
    elif p.rotation_mode=='AXIS_ANGLE':rotation='rotation_axis_angle'
    else:
     if name in previous:p.rotation_euler.make_compatible(previous[name])
     previous[name]=p.rotation_euler.copy();rotation='rotation_euler'
    p.keyframe_insert('location',frame=f,group=name)
    p.keyframe_insert(rotation,frame=f,group=name)
    p.keyframe_insert('scale',frame=f,group=name)
  # Dense sampled keys interpolate linearly without Bezier overshoot.
  for layer in new_action.layers:
   for strip in layer.strips:
    for bag in strip.channelbags:
     for curve in bag.fcurves:
      if any(curve.data_path.startswith(a.pose.bones[n].path_from_id()+'.') for n in controls):
       for key in curve.keyframe_points:
        if start<=key.co.x<=end:key.interpolation='LINEAR'
 except Exception:
  a.animation_data.action=original_action
  if original_action and original_slot:a.animation_data.action_slot=original_slot
  for n,basis in bases.items():a.pose.bones[n].matrix_basis=basis
  raise
 finally:
  for c,mute in constraints:c.mute=mute
  a.update_tag();scene.frame_set(frame,subframe=subframe);bpy.context.view_layer.update()
 return len(samples),len(controls)


def delete_control_keys(a):
 """Remove generated-bone channels from this armature's active action only."""
 require_offset_finished(a)
 state=json.loads(a.data['bobs_rig_state']);ad=a.animation_data
 if not ad or not ad.action:return 0
 prefixes=tuple(a.pose.bones[n].path_from_id()+'.' for n in state['generated'] if n in a.pose.bones)
 old=ad.action
 count=sum(c.data_path.startswith(prefixes) for l in old.layers for s in l.strips for b in s.channelbags for c in b.fcurves)
 if not count:return 0
 slot=ad.action_slot;old.use_fake_user=True
 action=old.copy();action.name=old.name+' | Controls Cleared';ad.action=action
 if slot:ad.action_slot=action.slots[slot.identifier]
 for layer in action.layers:
  for strip in layer.strips:
   for bag in strip.channelbags:
    for curve in list(bag.fcurves):
     if curve.data_path.startswith(prefixes):bag.fcurves.remove(curve)
 a.update_tag();bpy.context.view_layer.update()
 return count


