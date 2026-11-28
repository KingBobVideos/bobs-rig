# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Reusable foot contact: angle blend, planted support, and floor clearance.

build_model(armature, pairs) adds nondeforming proxies and preserves original
bone rest transforms, parenting, and mesh weights. Embedded text restores only
the driver function; building is explicit. All calculations are frame independent.
"""
import bpy
import math
import json
import uuid
from mathutils import Matrix, Vector, Quaternion, Euler
from functools import lru_cache

CONFIG_KEY = 'bobs_rig_foot_configs'
_CONFIGS = {}
UP = Vector((0, 0, 1))


def smooth(value):
    t = max(0., min(1., value))
    return t * t * (3. - 2. * t)


def soft_cap(value, limit, width):
    # A rounded clamp: its slope eases from one to zero near the limit.
    width = max(1e-8, min(width, limit * .4))
    t = max(0., min(1., (abs(value) - limit + width) / (2. * width)))
    rounded = min(abs(value), limit - width) + 2. * width * (t - .5 * t * t)
    return math.copysign(max(0., rounded), value)


def load_configs():
    _CONFIGS.clear()
    for armature in bpy.data.objects:
        if armature.type == 'ARMATURE' and CONFIG_KEY in armature.data:
            for config in json.loads(armature.data[CONFIG_KEY]):
                for key in ('ankle', 'ball', 'forward', 'hinge'):
                    config[key] = Vector(config[key])
                for key in ('foot_q', 'toe_q'):
                    config[key] = Quaternion(config[key])
                config['points'] = [(Vector(p), w) for p, w in config['points']]
                _CONFIGS[config['id']] = config
    solve.cache_clear()
    planted_contact.cache_clear()


def mesh_heights(config, foot_rotation, toe_rotation, normal):
    """Actual skinning weights determine sole clearance, independently of location."""
    ankle, ball = config['ankle'], config['ball']
    pivot = foot_rotation @ (ball - ankle)
    rotation = foot_rotation @ toe_rotation
    return [((foot_rotation @ (point - ankle)) * (1. - weight)
             + (pivot + rotation @ (point - ball)) * weight).dot(normal)
            for point, weight in config['points']]


@lru_cache(maxsize=256)
def planted_contact(uid, rx, ry, rz, nx, ny, nz, bank_limit):
    config = _CONFIGS[uid]
    rotation = Euler((rx, ry, rz), 'XYZ').to_quaternion()
    normal = Vector((nx, ny, nz))
    forward, hinge = config['forward'], config['hinge']
    local_normal = rotation.inverted() @ normal
    pitch = math.asin(max(-1., min(1., -(rotation @ forward).dot(normal))))
    bank = math.atan2(forward.dot(UP.cross(local_normal)), local_normal.z)
    bank = (bank + math.pi / 2.) % math.pi - math.pi / 2.
    tilt = math.acos(max(-1., min(1., (rotation @ UP).dot(normal))))
    start = math.radians(config.get('toe_side_release_start', 35.))
    end = math.radians(config.get('toe_side_release_end', 55.))

    # One activation weight for toe contact: fade out on the heel, side, or inversion.
    activation = (smooth((pitch + math.radians(12.)) / math.radians(12.))
                  * (1. - smooth((abs(bank) - start) / max(.001, end - start)))
                  * (1. - smooth((tilt - math.radians(80.)) / math.radians(30.))))
    limit = math.radians(max(0., min(80., bank_limit)))
    twist = soft_cap(bank, limit, math.radians(8.)) * activation
    twist *= smooth(max(0., local_normal.z) / .25)
    roll = Quaternion(forward, twist)
    toe_base = rotation @ roll
    direction, axis = toe_base @ forward, toe_base @ hinge
    upward_bend = max(0., math.atan2(-direction.dot(normal), -axis.cross(direction).dot(normal)))
    bend = -soft_cap(upward_bend, math.radians(80.), math.radians(8.)) * activation
    toe_rotation = roll @ Quaternion(hinge, bend)

    # Accommodate the weighted joint while retaining a level toe sole.
    heights = mesh_heights(config, rotation, toe_rotation, normal)
    sole = [heights[i] for i in config['front_patch'] if config['points'][i][1] > .9999]
    reference = min(sole, default=min(heights))
    drop = min([0.] + [(height - reference) / (1. - weight)
                      for height, (_, weight) in zip(heights, config['points']) if weight < .9999])
    drop = soft_cap(drop, config['size'] * .35, config['size'] * .035)
    drop *= activation * smooth(abs(twist) / math.radians(8.)) * bool(sole)
    support_height = config['clearance'] - min(h + w * drop
                      for h, (_, w) in zip(heights, config['points']))
    return bend, twist, drop, support_height


@lru_cache(maxsize=128)
def solve(uid, tx, ty, tz, rx, ry, rz, gx, gy, gz, grx, gry, grz, contact, release, bank_limit=30.):
    if uid not in _CONFIGS:
        load_configs()
    config = _CONFIGS[uid]
    if config.get('toes'):
        return solve_multiple(config, tx, ty, tz, rx, ry, rz, gx, gy, gz, grx, gry, grz, contact, release, bank_limit)
    contact = max(0., min(1., contact))
    rotation = Euler((rx, ry, rz), 'XYZ').to_quaternion()
    normal = Euler((grx, gry, grz), 'XYZ').to_quaternion() @ UP
    origin = Vector((gx, gy, gz + config['floor_z']))
    requested = config['ankle'] + Vector((tx, ty, tz))
    height = (requested - origin).dot(normal)
    bend, twist, drop, support = planted_contact(uid, rx, ry, rz, *normal, bank_limit)

    # The planted pose is angle-defined. Lift only releases bending and its joint offset.
    lift_weight = 1. - smooth(max(0., height - support) / max(.05, release * .75))
    bend *= contact * lift_weight
    drop *= contact * lift_weight
    twist *= contact
    toe_rotation = Quaternion(config['forward'], twist) @ Quaternion(config['hinge'], bend)
    position = requested + normal * (max(0., support - height) * contact)

    # Floor protection is separate from toe activation; it never changes foot rotation.
    heights = mesh_heights(config, rotation, toe_rotation, normal)
    lowest = (position - origin).dot(normal) + min(h + w * drop
              for h, (_, w) in zip(heights, config['points']))
    position += normal * (max(0., config['clearance'] - lowest) * contact)
    foot_q, toe_q = config['foot_q'], config['toe_q']
    location = foot_q.inverted() @ (position - config['ankle'])
    foot_pose = foot_q.inverted() @ rotation @ foot_q
    toe_pose = toe_q.inverted() @ toe_rotation @ toe_q
    toe_location = toe_q.inverted() @ (rotation.inverted() @ (normal * drop))
    return (tuple(location) + tuple(foot_pose) + tuple(toe_pose)
            + (0., bend, (position - requested).dot(normal), twist) + tuple(toe_location))


def bobs_rig_contact(uid, index, *args):
    return solve(uid, *args)[int(index)]


def register(load=True):
    bpy.app.driver_namespace['bobs_rig_contact'] = bobs_rig_contact
    if load:
        load_configs()


def toe_weight_cutoffs(points, toe_name):
    """Select toe support relative to the strongest available skin influence."""
    peak = max((w for _, w in points), default=0.)
    if peak <= 1e-6:
        raise ValueError('Toe weights are missing: ' + toe_name)
    return min(.7, peak * .9), min(.5, peak * .8)


def build_model(a=None,pairs=None):
 """Build paired contacts without editing any existing bone or vertex group.
 pairs maps a suffix to (foot, toe, shin, thigh); omitted pairs use Smash names.
 """
 a=a or bpy.context.object
 if a is None or a.type!='ARMATURE':raise ValueError('Select the character armature.')
 if CONFIG_KEY in a.data:register();return a
 pairs=pairs or {s:('Foot'+s,'Toe'+s,'Knee'+s,'Leg'+s) for s in ('L','R')}
 baseline={b.name:[list(row) for row in b.matrix_local] for b in a.data.bones}
 configs=[]
 for side,(fn,tn,kn,ln) in pairs.items():
  foot=a.data.bones[fn];toe=a.data.bones[tn]
  if a.pose.bones[fn].constraints or a.pose.bones[tn].constraints:raise ValueError('Existing foot constraints need inspection: '+fn)
  toe_family=[tn]+[b.name for b in toe.children_recursive if b.use_deform]
  ankle=foot.head_local.copy();ball=toe.head_local.copy();forward=toe.tail_local-ball;forward.z=0.;forward.normalize();hinge=Vector((0,0,1)).cross(forward).normalized();points=[]
  for o in bpy.data.objects:
   if o.type!='MESH' or not any(m.type=='ARMATURE' and m.object==a for m in o.modifiers):continue
   xf=a.matrix_world.inverted()@o.matrix_world
   for vertex in o.data.vertices:
    weights={o.vertex_groups[g.group].name:g.weight for g in vertex.groups};toe_weight=sum(weights.get(n,0.) for n in toe_family);total=weights.get(fn,0.)+toe_weight
    if total>.99:points.append((xf@vertex.co,toe_weight/total))
  if not points:raise ValueError('No foot mesh weights: '+fn)
  toe_cutoff,patch_cutoff=toe_weight_cutoffs(points,tn)
  if forward.length<1e-6:
   front=[p for p,w in points if w>toe_cutoff];back=[p for p,w in points if w<.3]
   if not front or not back:raise ValueError('Cannot infer the anatomical toe direction: '+tn)
   forward=sum(front,Vector())/len(front)-sum(back,Vector())/len(back);forward.z=0.
   if forward.length<1e-6:raise ValueError('Cannot infer the anatomical toe direction: '+tn)
   forward.normalize();hinge=Vector((0,0,1)).cross(forward).normalized()
  floor_z=min(p.z for p,w in points);size=max((ball-ankle).length,toe.length);toe_floor=min(p.z for p,w in points if w>toe_cutoff)
  patch=[i for i,(p,w) in enumerate(points) if w>patch_cutoff and (p-ball).dot(forward)>toe.length*.15 and p.z<toe_floor+size*.035]
  if not patch:raise ValueError('Cannot identify the toe sole: '+tn)
  configs.append({'id':uuid.uuid4().hex[:12],'side':side,'source_foot':fn,'source_toe':tn,'shin':kn,'thigh':ln,'ankle':list(ankle),'ball':list(ball),'forward':list(forward),'hinge':list(hinge),'foot_q':[1,0,0,0],'toe_q':[1,0,0,0],'points':[(list(p),w) for p,w in points],'floor_z':floor_z,'ankle_clearance':ankle.z-floor_z,'ball_clearance':ball.z-floor_z,'size':size,'front_patch':patch,'tolerance':size*.001,'clearance':0.})
 ground_z=min(c['floor_z'] for c in configs)
 for c in configs:c['floor_z']=ground_z;c['ankle_clearance']=c['ankle'][2]-ground_z;c['ball_clearance']=c['ball'][2]-ground_z
 bpy.context.view_layer.objects.active=a
 if a.mode!='OBJECT':bpy.ops.object.mode_set(mode='OBJECT')
 mirror=a.data.use_mirror_x;a.data.use_mirror_x=False;bpy.ops.object.mode_set(mode='EDIT');eb=a.data.edit_bones
 def new(name,head,length,parent=None,matrix=None):
  b=eb.new(name);b.head=head;b.tail=Vector(head)+Vector((0,length,0));b.use_deform=False
  if matrix is not None:b.matrix=matrix;b.length=length
  if parent:b.parent=eb[parent]
  return b
 for c in configs:
  s=c['side'];ankle=Vector(c['ankle']);ball=Vector(c['ball']);size=c['size']
  new('IK_Foot.'+s,ankle,size*.45)
  new('MCH_FootSolve.'+s,ankle,size*.3)
  new('MCH_ToeSolve.'+s,ball,size*.3,'MCH_FootSolve.'+s)
  new('MCH_FootOriginalAxes.'+s,ankle,size*.2,'MCH_FootSolve.'+s,Matrix(baseline[c['source_foot']]))
  new('MCH_ToeOriginalAxes.'+s,ball,size*.2,'MCH_ToeSolve.'+s,Matrix(baseline[c['source_toe']]))
 new('Ground',Vector((0,0,0)),max(c['size'] for c in configs)*.5)
 bpy.ops.object.mode_set(mode='OBJECT');a.data.use_mirror_x=mirror;a.data[CONFIG_KEY]=json.dumps(configs,separators=(',',':'));register()
 controls=a.data.collections.get('Feet_IK') or a.data.collections.new('Feet_IK');floor=a.data.collections.get('Feet Floor') or a.data.collections.new('Feet Floor');garbage=a.data.collections.get('Garbage') or a.data.collections.new('Garbage');legs=a.data.collections.get('Legs') or a.data.collections.new('Legs')
 for c in configs:
  s=c['side'];ctrl=a.pose.bones['IK_Foot.'+s];ctrl.rotation_mode='XYZ';ctrl.lock_scale=(True,True,True)
  for key,value,low,high in [('Contact',1.,0.,1.),('Lift Release',max(.15,(Vector(c['ball'])-Vector(c['ankle'])).length-(c['ankle'][2]-c['ball'][2])),.05,c['size']*3),('Toe Bank Limit',30.,0.,80.)]:
   ctrl[key]=value;ctrl.id_properties_ui(key).update(min=low,max=high,default=value)
  ctrl['Original Foot']=c['source_foot'];ctrl['Original Toe']=c['source_toe']
  variables=[(n,ctrl.name,t) for n,t in [('tx','LOC_X'),('ty','LOC_Y'),('tz','LOC_Z'),('rx','ROT_X'),('ry','ROT_Y'),('rz','ROT_Z')]]+[(n,'Ground',t) for n,t in [('gx','LOC_X'),('gy','LOC_Y'),('gz','LOC_Z'),('grx','ROT_X'),('gry','ROT_Y'),('grz','ROT_Z')]]
  for bone,path,start,count in [('MCH_FootSolve.'+s,'location',0,3),('MCH_FootSolve.'+s,'rotation_quaternion',3,4),('MCH_ToeSolve.'+s,'rotation_quaternion',7,4),('MCH_ToeSolve.'+s,'location',15,3)]:
   pb=a.pose.bones[bone];pb.rotation_mode='QUATERNION'
   for i in range(count):
    d=pb.driver_add(path,i).driver;d.expression="bobs_rig_contact('%s',%d,%s,c,r,b)"%(c['id'],start+i,','.join(n for n,b,t in variables))
    for name,bn,typ in variables:
     v=d.variables.new();v.name=name;v.type='TRANSFORMS';t=v.targets[0];t.id=a;t.bone_target=bn;t.transform_type=typ;t.transform_space='LOCAL_SPACE';t.rotation_mode='XYZ'
    for name,key in [('c','Contact'),('r','Lift Release'),('b','Toe Bank Limit')]:
     v=d.variables.new();v.name=name;v.type='SINGLE_PROP';v.targets[0].id=a;v.targets[0].data_path=ctrl.path_from_id()+'['+json.dumps(key)+']'
  for original,proxy in [(c['source_foot'],'MCH_FootOriginalAxes.'+s),(c['source_toe'],'MCH_ToeOriginalAxes.'+s)]:
   con=a.pose.bones[original].constraints.new('COPY_TRANSFORMS');con.name='Foot contact â€” preserve original axes';con.target=a;con.subtarget=proxy;con.target_space='POSE';con.owner_space='POSE'
  ik=a.pose.bones[c['shin']].constraints.new('IK');ik.name='Foot contact leg IK';ik.target=a;ik.subtarget='MCH_FootSolve.'+s;ik.chain_count=2;ik.use_tail=True;ik.use_rotation=False;ik.use_stretch=False;ik.iterations=500
  for name in [c['source_foot'],c['source_toe'],c['shin'],c['thigh']]:legs.assign(a.data.bones[name])
  controls.assign(ctrl.bone);ctrl.bone.display_type='OCTAHEDRAL';ctrl.bone.color.palette='THEME04'
  for prefix in ['MCH_FootSolve.','MCH_ToeSolve.','MCH_FootOriginalAxes.','MCH_ToeOriginalAxes.']:
   b=a.data.bones[prefix+s]
   for collection in list(b.collections):collection.unassign(b)
   garbage.assign(b);b.display_type='STICK'
 floor.assign(a.data.bones['Ground']);g=a.pose.bones['Ground'];g.rotation_mode='XYZ';g.lock_scale=(True,True,True)
 size=max(c['size'] for c in configs)*2.7;me=bpy.data.meshes.new('Ground square model');me.from_pydata([(-size,-size,0),(size,-size,0),(size,size,0),(-size,size,0)],[(0,1),(1,2),(2,3),(3,0)],[]);shape=bpy.data.objects.new('WGT_ModelGround',me);shape.hide_render=True;g.custom_shape=shape;g.use_custom_shape_bone_size=False;g.bone.color.palette='THEME04'
 garbage.is_visible=False;a.show_in_front=True
 for n,mat in baseline.items():assert max(abs(a.data.bones[n].matrix_local[i][j]-mat[i][j]) for i in range(4) for j in range(4))<1e-5,n
 a.update_tag();a.data.update_tag();bpy.context.view_layer.update();bpy.ops.object.mode_set(mode='POSE')
 for b in a.pose.bones:b.select=False
 selected=a.pose.bones['IK_Foot.'+configs[0]['side']];selected.select=True;a.data.bones.active=selected.bone
 print('MODEL_FOOT_READY',a.name,'original bones',len(baseline),'configs',[(c['side'],len(c['points'])) for c in configs])
 return a



def multiple_pose(config, rotation, normal, bank_limit, amount):
    """Cumulative toe rotations and pivots; each joint retains its rest offset."""
    rotations, pivots = [], []
    for node_index, node in enumerate(config['toes']):
        node_amount = amount[node_index] if isinstance(amount, (tuple, list)) else amount
        forward = Vector(node['forward'])
        hinge = UP.cross(forward).normalized()
        local_normal = rotation.inverted() @ normal
        pitch = math.asin(max(-1., min(1., -(rotation @ forward).dot(normal))))
        bank = math.atan2(forward.dot(UP.cross(local_normal)), local_normal.z)
        bank = (bank + math.pi / 2.) % math.pi - math.pi / 2.
        tilt = math.acos(max(-1., min(1., (rotation @ UP).dot(normal))))
        activation = (smooth((pitch + math.radians(12.)) / math.radians(12.))
                      * (1. - smooth((abs(bank) - math.radians(35.)) / math.radians(20.)))
                      * (1. - smooth((tilt - math.radians(80.)) / math.radians(30.))))
        twist = soft_cap(bank, math.radians(max(0., min(80., bank_limit))), math.radians(8.)) if bank_limit > 0 else 0.
        twist *= activation * smooth(max(0., local_normal.z) / .25) * node_amount
        roll = Quaternion(forward, twist)
        direction, axis = rotation @ roll @ forward, rotation @ roll @ hinge
        bend = max(0., math.atan2(-direction.dot(normal), -axis.cross(direction).dot(normal)))
        bend = -soft_cap(bend, math.radians(80.), math.radians(8.)) * activation * node_amount
        correction = Quaternion().slerp(roll @ Quaternion(hinge, bend), node.get('chain_share', 1.))
        correction.normalize()
        parent = node['parent']
        pivot = Vector(node['pivot'])
        if parent >= 0:
            pivot = pivots[parent] + rotations[parent] @ (pivot - Vector(config['toes'][parent]['pivot']))
        pivots.append(pivot)
        rotations.append(correction)
    return rotations, pivots


def multiple_heights(config, rotation, normal, rotations, pivots):
    ankle = config['ankle']
    result = []
    for point, weights in config['surface']:
        point = Vector(point)
        posed = (point - ankle) * max(0., 1. - sum(weights))
        for i, weight in enumerate(weights):
            if weight:
                node = config['toes'][i]
                posed += (pivots[i] - ankle + rotations[i] @ (point - Vector(node['pivot']))) * weight
        result.append((rotation @ posed).dot(normal))
    return result


def solve_multiple(config, tx, ty, tz, rx, ry, rz, gx, gy, gz, grx, gry, grz, contact, release, bank_limit):
    contact = max(0., min(1., contact))
    rotation = Euler((rx, ry, rz), 'XYZ').to_quaternion()
    normal = Euler((grx, gry, grz), 'XYZ').to_quaternion() @ UP
    origin = Vector((gx, gy, gz + config['floor_z']))
    requested = config['ankle'] + Vector((tx, ty, tz))
    height = (requested - origin).dot(normal)
    rotations, pivots = multiple_pose(config, rotation, normal, bank_limit, 1.)
    support = config['clearance'] - min(multiple_heights(config, rotation, normal, rotations, pivots))
    # A branch releases according to its own sole distance. A shared base uses
    # its entire subtree, so either child can keep that base engaged.
    heights = multiple_heights(config, rotation, normal, rotations, pivots)
    planted_height = max(height, support)
    amount = []
    for node in config['toes']:
        patch = node.get('patch', range(len(heights)))
        gap = planted_height + min((heights[i] for i in patch), default=min(heights)) - config['clearance']
        amount.append(contact * (1. - smooth(max(0., gap) / max(.05, release * .75))))
    rotations, pivots = multiple_pose(config, rotation, normal, bank_limit, amount)
    support = config['clearance'] - min(multiple_heights(config, rotation, normal, rotations, pivots))
    position = requested + normal * (max(0., support - height) * contact)
    foot_q = config['foot_q']
    location = foot_q.inverted() @ (position - config['ankle'])
    foot_pose = foot_q.inverted() @ rotation @ foot_q
    channels = []
    for node, correction, pivot in zip(config['toes'], rotations, pivots):
        axes = Quaternion(node['axes'])
        q = axes.inverted() @ correction @ axes
        loc = axes.inverted() @ (pivot - Vector(node['pivot']))
        channels.append((tuple(q), tuple(loc)))
    first_q, first_loc = channels[0]
    result = tuple(location) + tuple(foot_pose) + first_q + (0., 0., (position-requested).dot(normal), 0.) + first_loc
    return result + tuple(v for q, loc in channels[1:] for v in q + loc)

