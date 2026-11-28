# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Keep IK elongation on local Y while retaining source animation scale."""
import bpy,json

def unstretched_scale(object_name,bone_name,axis,*dependencies):
    a=bpy.data.objects[object_name]
    def pose(name):
        p=a.pose.bones[name];b=p.bone
        if p.parent:
            return b.convert_local_to_pose(p.matrix_basis,b.matrix_local,
                parent_matrix=pose(p.parent.name),parent_matrix_local=p.parent.bone.matrix_local)
        return b.convert_local_to_pose(p.matrix_basis,b.matrix_local)
    return pose(bone_name).to_scale()[int(axis)]

def register():
    bpy.app.driver_namespace['bobs_rig_unstretched_scale']=unstretched_scale

def scale_driver(a,owner,path,index,source,axis):
    f=owner.driver_add(path,index) if index is not None else owner.driver_add(path)
    d=f.driver
    for v in list(d.variables):d.variables.remove(v)
    # Animation time is the only external dependency. Reading the original
    # transform channels as constraint-driver targets creates self-cycles.
    v=d.variables.new();v.name='frame';v.type='SINGLE_PROP';v.targets[0].id_type='SCENE';v.targets[0].id=bpy.context.scene;v.targets[0].data_path='frame_current'
    d.expression='bobs_rig_unstretched_scale('+json.dumps(a.name)+','+json.dumps(source)+','+str(axis)+',frame)'
    return f

def configure(a,chains):
    register()
    for source,(proxy,role,side) in chains.items():
        pb=a.pose.bones[proxy];pb.bone.inherit_scale='NONE'
        for axis in range(3):scale_driver(a,pb,'scale',axis,source,axis)
        original=a.pose.bones[source]
        con=original.constraints.get('BR | Length-only Stretch') or original.constraints.new('LIMIT_SCALE')
        con.name='BR | Length-only Stretch';con.owner_space='POSE'
        axes=(0,1,2) if role in ('hand','foot') else (0,2)
        for axis in axes:
            letter='xyz'[axis];setattr(con,'use_min_'+letter,True);setattr(con,'use_max_'+letter,True)
            scale_driver(a,con,'min_'+letter,None,source,axis);scale_driver(a,con,'max_'+letter,None,source,axis)
        f=con.driver_add('influence');d=f.driver
        for v in list(d.variables):d.variables.remove(v)
        d.expression='v'
        v=d.variables.new();v.name='v';v.type='SINGLE_PROP';v.targets[0].id_type='ARMATURE';v.targets[0].id=a.data
        v.targets[0].data_path='['+json.dumps(('IK Arm ' if role in ('upper_arm','forearm','hand') else 'IK Foot ')+('Left' if side=='L' else 'Right'))+']'
    a.update_tag();bpy.context.view_layer.update()

