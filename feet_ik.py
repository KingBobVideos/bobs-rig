# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Foot IK uses the same reachable three-bone chain as hand IK."""
import bpy,json,inspect
from mathutils import Vector,Matrix,Quaternion
from . import stretch

def actual_toe_contact(uid,index,px,py,pz,*values):
    backend=bpy.app.driver_namespace['bobs_rig_contact'].__globals__
    config=backend['_CONFIGS'][uid]
    v=values[:9]
    rotation=Matrix(tuple(tuple(v[row*3+col] for col in range(3)) for row in range(3))).to_quaternion()@Quaternion(config['original_foot_q']).inverted()
    position=Vector((px,py,pz))+Vector(values[18:21])-config['ankle']-Vector(values[21:24])
    return backend['solve'](uid,*position,*rotation.to_euler('XYZ'),*values[9:18])[int(index)]

def register():
    bpy.app.driver_namespace['bobs_rig_actual_toe']=actual_toe_contact

def configure(a,maps,state):
    configs=json.loads(a.data['bobs_rig_foot_configs'])
    bpy.context.view_layer.objects.active=a
    mode=a.mode
    if mode!='OBJECT':bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.mode_set(mode='EDIT');eb=a.data.edit_bones
    for side,m in maps.items():
        source=eb[m['foot']]
        n='BR_Foot.'+side
        if n not in eb:
            b=eb.new(n);b.head=source.head;b.tail=source.tail;b.matrix=source.matrix;b.length=source.length;b.parent=eb['BR_Shin.'+side];b.use_deform=False
        target='FootIKTarget.'+side
        if target not in eb:
            b=eb.new(target);b.head=source.tail;b.tail=source.tail+Vector((0,max(.05,source.length*.25),0));matrix=source.matrix.copy();matrix.translation=source.tail;b.matrix=matrix;b.length=max(.05,source.length*.25);b.parent=eb['MCH_FootSolve.'+side];b.use_deform=False
        eb['MCH_ToeSolve.'+side].parent=source
    bpy.ops.object.mode_set(mode='POSE')
    chains={}
    for side,m in maps.items():
        for c in list(a.pose.bones['BR_Shin.'+side].constraints):
            if c.type=='IK' and c.name.startswith('BR |'):a.pose.bones['BR_Shin.'+side].constraints.remove(c)
        source=a.pose.bones[m['foot']];proxy=a.pose.bones['BR_Foot.'+side];proxy.rotation_mode=source.rotation_mode
        for path in ('location','rotation_quaternion' if source.rotation_mode=='QUATERNION' else 'rotation_euler'):
            for i in range(len(getattr(source,path))):
                d=proxy.driver_add(path,i).driver
                for v in list(d.variables):d.variables.remove(v)
                d.expression='v';v=d.variables.new();v.name='v';v.type='SINGLE_PROP';v.targets[0].id=a;v.targets[0].data_path=source.path_from_id(path)+'['+str(i)+']'
        for c in source.constraints:
            if c.type=='COPY_TRANSFORMS' and c.name.startswith('BR |'):c.subtarget=proxy.name
        con=proxy.constraints.get('BR | Foot IK') or proxy.constraints.new('IK');con.name='BR | Foot IK';con.target=a;con.subtarget='FootIKTarget.'+side;con.chain_count=3;con.use_tail=True;con.use_rotation=True;con.iterations=500;con.use_stretch=state['options']['build_stretch'];con.weight=con.orient_weight=1.;proxy.ik_stretch=0.
        chains[m['foot']]=(proxy.name,'foot',side)
        for n in (proxy.name,'FootIKTarget.'+side):
            b=a.data.bones[n]
            for group in list(b.collections):group.unassign(b)
            a.data.collections_all['Garbage'].assign(b);b.display_type='STICK'
    stretch.configure(a,chains)
    for config in configs:
        side=config['side'];source=a.pose.bones[config['source_foot']];control=a.pose.bones['IK_Foot.'+side];goal=a.pose.bones['MCH_FootSolve.'+side]
        config['original_foot_q']=list(source.bone.matrix_local.to_quaternion())
        for f in a.animation_data.drivers:
            if not f.data_path.startswith(a.pose.bones['MCH_ToeSolve.'+side].path_from_id()):continue
            d=f.driver;index=f.array_index+(7 if f.data_path.endswith('rotation_quaternion') else 15)
            for v in list(d.variables):d.variables.remove(v)
            variables=[]
            for axis,name in enumerate(('px','py','pz')):variables.append((name,source.path_from_id()+'.matrix[3]['+str(axis)+']'))
            for row in range(3):
                for col in range(3):variables.append(('m'+str(row)+str(col),source.path_from_id()+'.matrix['+str(col)+']['+str(row)+']'))
            for name,path in variables:
                v=d.variables.new();v.name=name;v.type='SINGLE_PROP';v.targets[0].id=a;v.targets[0].data_path=path
            for name,typ in [('gx','LOC_X'),('gy','LOC_Y'),('gz','LOC_Z'),('grx','ROT_X'),('gry','ROT_Y'),('grz','ROT_Z')]:
                v=d.variables.new();v.name=name;v.type='TRANSFORMS';t=v.targets[0];t.id=a;t.bone_target='Ground';t.transform_type=typ;t.transform_space='LOCAL_SPACE';t.rotation_mode='XYZ'
            for name,key in [('c','Contact'),('r','Lift Release'),('b','Toe Bank Limit')]:
                v=d.variables.new();v.name=name;v.type='SINGLE_PROP';v.targets[0].id=a;v.targets[0].data_path=control.path_from_id()+'['+json.dumps(key)+']'
            for prefix,p in [('c',control),('s',goal)]:
                for axis in range(3):
                    v=d.variables.new();v.name=prefix+'xyz'[axis];v.type='SINGLE_PROP';v.targets[0].id=a;v.targets[0].data_path=p.path_from_id()+'.matrix[3]['+str(axis)+']'
            d.expression="bobs_rig_actual_toe('%s',%d,%s,gx,gy,gz,grx,gry,grz,c,r,b,cx,cy,cz,sx,sy,sz)"%(config['id'],index,','.join(n for n,p in variables))
    a.data['bobs_rig_foot_configs']=json.dumps(configs)
    from . import contact
    contact.register();register()
    state['generated']=[b.name for b in a.data.bones if b.name not in state['original_bones']]
    state['foot_ik_chain']='Three-bone reachable foot chain'
    a.data['bobs_rig_state']=json.dumps(state)
    # Keep experimental files reloadable without rebuilding the rig.
    source=inspect.getsource(contact)+'\nregister()\n'+inspect.getsource(stretch)+'\nregister()\n'+inspect.getsource(actual_toe_contact)+"\nbpy.app.driver_namespace['bobs_rig_actual_toe']=actual_toe_contact\n"
    text=bpy.data.texts.get('Bobs Rig Driver Runtime.py') or bpy.data.texts.new('Bobs Rig Driver Runtime.py');text.clear();text.write(source);text.use_module=True
    for d in a.animation_data.drivers:d.driver.expression=d.driver.expression
    a.update_tag();bpy.context.view_layer.update()
