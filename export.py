# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Bake evaluated game-bone motion in place without editing generated controls."""
import bpy,json,math
from mathutils import Matrix
from .rig import STATE, SLIDERS, CHECKS
from .offset_curves import action_curves

TRANSFORMS=('location','rotation_quaternion','rotation_euler','rotation_axis_angle','scale')

def bake_game_skeleton(context, source, start=None, end=None, step=1):
    if start is None or end is None:
        from .animation_match import animation_range
        start, end = animation_range(source)
    if end<start or step<1:
        raise ValueError('Choose a valid frame range and a step of at least 1.')
    from . import animation_offset
    if animation_offset._ACTIVE and animation_offset._ACTIVE.obj==source:
        raise ValueError('Apply or discard Animation Offset before baking the game skeleton.')
    ad=source.animation_data_create()
    if ad.use_nla and any(not t.mute and len(t.strips) for t in ad.nla_tracks):
        raise ValueError('Bake or mute active NLA tracks before baking the game skeleton in place.')
    if ad.action and (ad.action_blend_type!='REPLACE' or abs(ad.action_influence-1.)>1e-6):
        raise ValueError('Set the active Action to Replace blending at full influence before baking.')
    state=json.loads(source.data[STATE])
    originals=[n for n in state['export_bones'] if n in source.pose.bones]
    if not originals:raise ValueError('No original game bones were found.')
    # Imported deformation helpers remain driven by the original game bones.
    # Their constrained matrices may contain shear even when the driving bones
    # can be baked exactly; flattening those mechanisms would change the mesh.
    preserved_helpers=[]
    for name in originals:
        p=source.pose.bones[name];old=state['original_bones'].get(name,{})
        helper=(name.startswith('H_') or any('helper' in c.lower() for c in old.get('collections',[])))
        imported=bool(p.constraints) and all(c.name in old.get('constraints',[]) for c in p.constraints)
        independent=all(c.mute or (getattr(c,'target',None)==source and getattr(c,'subtarget','') in originals)
                        for c in p.constraints)
        if helper and imported and independent:preserved_helpers.append(name)
    originals.sort(key=lambda n:len(source.data.bones[n].parent_recursive))
    baked_bones=[n for n in originals if n not in preserved_helpers]
    scene=context.scene;frame,subframe=scene.frame_current,scene.frame_subframe
    old_action,old_slot=ad.action,ad.action_slot
    old_fake=old_action.use_fake_user if old_action else False
    initial={n:source.pose.bones[n].matrix_basis.copy() for n in originals}
    paths={source.pose.bones[n].path_from_id(p) for n in baked_bones for p in TRANSFORMS}
    constraints=[(c,c.mute) for n in baked_bones for c in source.pose.bones[n].constraints]
    drivers=[(d,d.mute) for d in ad.drivers if d.data_path in paths]
    times=list(range(start,end+1,step))
    if times[-1]!=end:times.append(end)
    setting_values={k:source.data[k] for k in SLIDERS+CHECKS if k in source.data}
    setting_paths={'['+json.dumps(k)+']' for k in setting_values}
    setting_ad=source.data.animation_data
    setting_action=setting_ad.action if setting_ad else None
    setting_slot=setting_ad.action_slot if setting_ad else None
    setting_fake=setting_action.use_fake_user if setting_action else False
    setting_drivers=[(d,d.mute) for d in setting_ad.drivers if d.data_path in setting_paths] if setting_ad else []
    settings_copy=None
    samples=[];baked=None;approximated=set();max_pose_error=0.;max_joint_error=0.
    try:
        # Capture everything before changing any animation or rig influence.
        for f in times:
            scene.frame_set(f);context.view_layer.update();row={};predicted={}
            for name in originals:
                p=source.pose.bones[name];b=p.bone;matrix=p.matrix.copy()
                kwargs=({'parent_matrix':predicted.get(p.parent.name,p.parent.matrix),'parent_matrix_local':p.parent.bone.matrix_local}
                        if p.parent else {})
                if name in preserved_helpers:
                    row[name]=(None,None,None,matrix)
                    continue
                basis=b.convert_local_to_pose(matrix,b.matrix_local,invert=True,**kwargs)
                loc,q,scale=basis.decompose()
                reconstructed=Matrix.LocRotScale(loc,q,scale)
                error=max(abs(x-y) for r1,r2 in zip(basis,reconstructed) for x,y in zip(r1,r2))
                magnitude=max(1.,max(abs(x) for row_ in basis for x in row_))
                if not all(math.isfinite(x) for rr in reconstructed for x in rr):
                    raise ValueError(f'Invalid transform on {name} at frame {f}; the bake was rolled back.')
                if error>1e-4*magnitude:approximated.add(name)
                # Solve each child against its baked parent to avoid drift from
                # decomposing an entire chain against unavailable sheared poses.
                predicted[name]=b.convert_local_to_pose(reconstructed,b.matrix_local,**kwargs)
                row[name]=(loc,q,scale,matrix)
            samples.append((f,row))
        if old_action:
            baked=old_action.copy();baked.name=old_action.name+' | Baked Game Bones'
            ad.action=baked
            if old_slot:ad.action_slot=baked.slots[old_slot.identifier]
            curves=action_curves(ad)
            # Keep every non-game channel exactly as it was in the source action.
            for curve in list(curves):
                if curve.data_path in paths:curves.remove(curve)
        else:
            baked=bpy.data.actions.new(source.name+' | Baked Game Bones');ad.action=baked
        for c,_ in constraints:c.mute=True
        for d,_ in drivers:d.mute=True
        previous={}
        for f,row in samples:
            scene.frame_set(f)
            for name,(loc,q,scale,_) in row.items():
                if name in preserved_helpers:continue
                p=source.pose.bones[name];p.location=loc;p.scale=scale
                if p.rotation_mode=='QUATERNION':
                    if name in previous and q.dot(previous[name])<0:q=-q
                    p.rotation_quaternion=q;previous[name]=q.copy();rotation='rotation_quaternion'
                elif p.rotation_mode=='AXIS_ANGLE':
                    axis,angle=q.to_axis_angle();p.rotation_axis_angle=(angle,*axis);rotation='rotation_axis_angle'
                else:
                    e=q.to_euler(p.rotation_mode)
                    if name in previous:e.make_compatible(previous[name])
                    p.rotation_euler=e;previous[name]=e.copy();rotation='rotation_euler'
                for path in ('location',rotation,'scale'):p.keyframe_insert(path,frame=f,group=name)
        for curve in action_curves(ad):
            if curve.data_path in paths:
                for key in curve.keyframe_points:key.interpolation='LINEAR'
        # A completed bake owns the game-bone motion; disable all rig sliders.
        # Preserve animated slider values in a separate backed-up data Action.
        if setting_action:
            old_curves=action_curves(setting_ad)
            if any(c.data_path in setting_paths for c in old_curves):
                settings_copy=setting_action.copy();settings_copy.name=setting_action.name+' | Rig Disabled After Bake'
                setting_ad.action=settings_copy
                if setting_slot:setting_ad.action_slot=settings_copy.slots[setting_slot.identifier]
                for curve in action_curves(setting_ad):
                    if curve.data_path in setting_paths:curve.mute=True
                setting_action.use_fake_user=True
        for driver,_ in setting_drivers:driver.mute=True
        for key in setting_values:source.data[key]=False if key in CHECKS else 0.
        source.data.update_tag()
        # Keep constraints available for further editing. With rig sliders at
        # zero the generated constraints no longer override the baked keys.
        for constraint, muted in constraints:constraint.mute=muted
        source.update_tag()
        for f,row in samples:
            scene.frame_set(f);context.view_layer.update()
            for name,(_,_,_,expected) in row.items():
                actual=source.pose.bones[name].matrix
                error=max(abs(x-y) for r1,r2 in zip(actual,expected) for x,y in zip(r1,r2))
                magnitude=max(1.,max(abs(x) for rr in expected for x in rr))
                max_pose_error=max(max_pose_error,error)
                max_joint_error=max(max_joint_error,(actual.translation-expected.translation).length)
                if not math.isfinite(error):
                    raise ValueError(f'Invalid baked transform on {name} at frame {f}.')
                if not approximated and error>2e-4*magnitude:
                    raise ValueError(f'Could not preserve {name} at frame {f}; the bake was rolled back.')
        if old_action:old_action.use_fake_user=True
        state['in_place_bake']={'source_action':old_action.name if old_action else None,
            'baked_action':baked.name,'range':[start,end,step],'preserved_helpers':preserved_helpers,
            'approximated_shear_bones':sorted(approximated),'max_pose_matrix_error':max_pose_error,
            'max_joint_position_error':max_joint_error,
            'constraint_mutes':[[c.id_data.name,c.path_from_id(),v] for c,v in constraints],
            'driver_mutes':[[d.data_path,d.array_index,v] for d,v in drivers],
            'rig_values_before_bake':setting_values,
            'rig_settings_source_action':setting_action.name if setting_action else None,
            'rig_setting_driver_mutes':[[d.data_path,d.array_index,v] for d,v in setting_drivers]}
        source.data[STATE]=json.dumps(state)
        return len(baked_bones),len(samples)
    except Exception:
        if settings_copy:
            setting_ad.action=setting_action
            if setting_action:
                setting_action.use_fake_user=setting_fake
                if setting_slot:setting_ad.action_slot=setting_slot
            if not settings_copy.users:bpy.data.actions.remove(settings_copy)
        for driver,value in setting_drivers:driver.mute=value
        for key,value in setting_values.items():source.data[key]=value
        ad.action=old_action
        if old_action:
            old_action.use_fake_user=old_fake
            if old_slot:ad.action_slot=old_slot
        for c,value in constraints:c.mute=value
        for d,value in drivers:d.mute=value
        for name,basis in initial.items():source.pose.bones[name].matrix_basis=basis
        if baked and not baked.users:bpy.data.actions.remove(baked)
        raise
    finally:
        source.update_tag();scene.frame_set(frame,subframe=subframe);context.view_layer.update()
