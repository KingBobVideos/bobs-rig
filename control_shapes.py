# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

import bpy,json
from mathutils import Vector

def forward_foot_shapes(a,state=None):
 configs=json.loads(a.data['bobs_rig_foot_configs'])
 shape_name='WGT_BobsRig_FootForward'
 shape=bpy.data.objects.get(shape_name)
 if shape is None:
  mesh=bpy.data.meshes.new(shape_name)
  # A native-looking octahedron with its tip aimed toward the toes (-Y).
  mesh.from_pydata([(0,0,0),(-.13,-.22,0),(0,-.22,.13),(.13,-.22,0),(0,-.22,-.13),(0,-1,0)],[],[(0,2,1),(0,3,2),(0,4,3),(0,1,4),(5,1,2),(5,2,3),(5,3,4),(5,4,1)])
  shape=bpy.data.objects.new(shape_name,mesh);shape.hide_render=True
 for c in configs:
  p=a.pose.bones['IK_Foot.'+c['side']]
  direction=p.bone.matrix_local.to_3x3().inverted()@Vector(c['forward'])
  rotation=Vector((0,-1,0)).rotation_difference(direction)
  p.custom_shape=shape;p.custom_shape_rotation_euler=rotation.to_euler();p.use_custom_shape_bone_size=True;p.custom_shape_scale_xyz=(1,1,1);p.bone.show_wire=False
 own_state=state is None
 if own_state:state=json.loads(a.data['bobs_rig_state'])
 state['shape_objects']=list(set(state.get('shape_objects',[])+[shape_name]))
 if own_state:a.data['bobs_rig_state']=json.dumps(state)
 a.update_tag();bpy.context.view_layer.update()

