# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Bob's Rig: mappings, reversible rig generation, and shared controls."""
import bpy
import json
import math
import re
from mathutils import Matrix, Vector
from . import contact

STATE = 'bobs_rig_state'
PREFIX = 'BR | '
SLIDERS = ('IK Arm Left', 'IK Arm Right', 'IK Foot Left', 'IK Foot Right',
           'IK Foot/Toe Floor', 'Target Head', 'Target Spine')
CHECKS = ('IK Arm Stretch', 'IK Foot Stretch')
ROLES = ('foot', 'toe', 'shin', 'thigh', 'hand', 'forearm', 'upper_arm')
LEGACY = 'model_foot_contact_configs'


def armature(context):
    obj = context.object
    if obj and obj.type == 'ARMATURE':
        return obj
    return obj.find_armature() if obj else None


def bound_meshes(a):
    return [o for o in bpy.data.objects if o.type == 'MESH'
            and any(m.type == 'ARMATURE' and m.object == a for m in o.modifiers)]


def normalized(name):
    return re.sub(r'[^a-z0-9]', '', name.lower().split(':')[-1])


def detect(a, settings):
    aliases = {
        'foot': ('foot', 'ankle'), 'toe': ('toe', 'toebase', 'ball'),
        'shin': ('knee', 'shin', 'calf', 'lowerleg', 'leg2'),
        'thigh': ('leg', 'thigh', 'upperleg', 'leg1'),
        'hand': ('hand', 'wrist'), 'forearm': ('arm', 'forearm', 'lowerarm', 'arm2'),
        'upper_arm': ('shoulder', 'upperarm', 'arm1'),
    }
    names = {normalized(b.name): b.name for b in a.data.bones
             if not b.name.startswith(('H_', 'MCH_', 'BR_', 'IK_')) and '_DEF' not in b.name}
    for side, word in [('l', 'left'), ('r', 'right')]:
        for role in ROLES:
            candidates = [base + side for base in aliases[role]]
            candidates += [word + base for base in aliases[role]]
            candidates += [base + word for base in aliases[role]]
            value = next((names[n] for n in candidates if n in names), '')
            setattr(settings, role + '_' + side, value)
        # The hierarchy resolves ambiguous names, including Blender and Mixamo chains.
        for child, parent in [('toe', 'foot'), ('foot', 'shin'), ('shin', 'thigh'),
                              ('hand', 'forearm'), ('forearm', 'upper_arm')]:
            n = getattr(settings, child + '_' + side)
            if n and a.data.bones[n].parent:
                parent_name = a.data.bones[n].parent.name
                if child != 'toe' or not getattr(settings, parent + '_' + side):
                    setattr(settings, parent + '_' + side, parent_name)
    for role, candidates in [('hips', ('Hip', 'Hips', 'pelvis')),
                             ('neck', ('Neck', 'neck_01')),
                             ('head', ('Head', 'head_01'))]:
        setattr(settings, role, next((names[normalized(n)] for n in candidates
                                     if normalized(n) in names), ''))


def mapping(settings):
    return {side: {role: getattr(settings, role + '_' + side.lower()) for role in ROLES}
            for side in ('L', 'R')}


def drive(a, owner, path, prop, expression='v'):
    fcurve = owner.driver_add(path)
    d = fcurve.driver
    d.type = 'SCRIPTED'
    d.expression = expression
    for variable in list(d.variables):
        d.variables.remove(variable)
    v = d.variables.new()
    v.name, v.type = 'v', 'SINGLE_PROP'
    t = v.targets[0]
    t.id_type, t.id = 'ARMATURE', a.data
    t.data_path = '[' + json.dumps(prop) + ']'
    return fcurve


def set_property(a, name, boolean=False):
    if name not in a.data:
        a.data[name] = False if boolean else 0.
    if boolean:
        a.data.id_properties_ui(name).update(default=False)
    else:
        a.data.id_properties_ui(name).update(min=0., max=1., default=0.)


def snapshot(a):
    properties = {}
    for n in SLIDERS + CHECKS:
        if n in a.data:
            properties[n] = {'value': a.data[n], 'ui': a.data.id_properties_ui(n).as_dict()}
    return {
        'version': 1,
        'original_bones': {b.name: {'deform': b.use_deform,
            'collections': [c.name for c in b.collections],
            'display': getattr(b, 'display_type', None), 'color': b.color.palette,
            'stretch': a.pose.bones[b.name].ik_stretch,
            'constraints': [c.name for c in a.pose.bones[b.name].constraints]}
            for b in a.data.bones},
        'drivers': [[f.data_path, f.array_index, f.driver.expression]
                    for f in a.animation_data.drivers] if a.animation_data else [],
        'properties': properties,
        'collections': [c.name for c in a.data.collections_all],
        'collection_visibility': {c.name: c.is_visible for c in a.data.collections_all},
        'generated': [],
        'old_contact': a.data.get(LEGACY),
        'old_contact_control': {},
    }


def preflight(a, settings):
    if a.data.users > 1:
        raise ValueError('Make the armature data single-user before building.')
    if a.data.library or a.library:
        raise ValueError('Make a local editable copy of this armature first.')
    if STATE in a.data:
        raise ValueError('This armature already has Bob\'s Rig. Use its Controls panel.')
    maps = mapping(settings)
    enabled = []
    if settings.build_feet:
        enabled += [maps[s][r] for s in maps for r in ('foot', 'toe', 'shin', 'thigh')]
    if settings.build_arms:
        enabled += [maps[s][r] for s in maps for r in ('hand', 'forearm', 'upper_arm')]
    if settings.build_targets:
        enabled += [settings.hips, settings.neck, settings.head]
    if not enabled:
        raise ValueError('Enable at least one part of the rig.')
    missing = [n or '(unassigned bone)' for n in enabled if not n or n not in a.data.bones]
    if missing:
        raise ValueError('Complete the bone mapping: ' + ', '.join(missing))
    if len(enabled) != len(set(enabled)):
        raise ValueError('Each role needs its own bone; inspect duplicate mappings.')
    for side, m in maps.items():
        for child, parent, active in [('toe', 'foot', settings.build_feet),
                ('foot', 'shin', settings.build_feet), ('shin', 'thigh', settings.build_feet),
                ('hand', 'forearm', settings.build_arms), ('forearm', 'upper_arm', settings.build_arms)]:
            if active and a.data.bones[m[child]].parent != a.data.bones[m[parent]]:
                raise ValueError(side + ': ' + child + ' must be a child of ' + parent + '.')
    legacy = LEGACY in a.data
    if settings.build_feet and not legacy:
        for n in ('Ground',) + tuple('IK_Foot.' + s for s in maps):
            if n in a.data.bones:
                raise ValueError('Control name already exists: ' + n)
    if settings.build_feet and legacy:
        c = json.loads(a.data[LEGACY])
        if {x['source_foot'] for x in c} != {maps[s]['foot'] for s in maps}:
            raise ValueError('Existing contact setup does not match the mapped feet.')
    if settings.build_feet and legacy and a.animation_data:
        edited = [a.pose.bones['IK_Foot.' + side].path_from_id() + '["Contact"]' for side in maps]
        edited += [c.path_from_id('influence') for side, m in maps.items() for n in (m['foot'], m['toe'], m['shin']) for c in a.pose.bones[n].constraints if c.name.startswith('Foot contact')]
        if any(f.data_path in edited for f in a.animation_data.drivers):
            raise ValueError('Existing custom IK influence drivers need inspection before adoption.')
    if settings.build_arms:
        for side, m in maps.items():
            if a.pose.bones[m['hand']].constraints:
                raise ValueError('Inspect existing hand constraints before building: ' + m['hand'])
            for name in ('HandIK.' + side, 'BR_HandTarget.' + side):
                if name in a.data.bones:
                    raise ValueError('Control name already exists: ' + name)
    if settings.build_targets and any(n in a.data.bones for n in ('SpineTarget', 'HeadTarget')):
        raise ValueError('Existing spine/head target controls need manual inspection.')
    for side in maps:
        for part in ('Thigh', 'Shin', 'UpperArm', 'Forearm', 'Hand'):
            if 'BR_' + part + '.' + side in a.data.bones:
                raise ValueError('Control chain already exists: ' + part + '.' + side)
    return maps


def build(a, settings):
    maps = preflight(a, settings)
    state = snapshot(a)
    state['mapping'] = maps
    state['options'] = {n: getattr(settings, n) for n in ('build_feet', 'build_arms', 'build_stretch', 'build_targets')}
    state['generated'] = []
    excluded = set()
    if state['old_contact']:
        excluded.add('Ground')
        for cfg in json.loads(state['old_contact']):
            excluded.update(prefix + cfg['side'] for prefix in ('IK_Foot.', 'MCH_FootSolve.',
                'MCH_ToeSolve.', 'MCH_FootOriginalAxes.', 'MCH_ToeOriginalAxes.'))
    state['export_bones'] = [n for n in state['original_bones'] if n not in excluded]
    state['show_in_front'] = a.show_in_front
    state['mirror'] = a.data.use_mirror_x
    a.data[STATE] = json.dumps(state)
    try:
        _build(a, settings, maps, state)
        state['generated'] = [b.name for b in a.data.bones if b.name not in state['original_bones']]
        a.data[STATE] = json.dumps(state)
    except Exception:
        state['generated'] = [b.name for b in a.data.bones if b.name not in state['original_bones']]
        a.data[STATE] = json.dumps(state)
        remove(a)
        raise
    return state


def _build(a, settings, maps, state):
    bpy.context.view_layer.objects.active = a
    for name in SLIDERS:
        set_property(a, name)
    for name in CHECKS:
        set_property(a, name, True)
    if settings.build_feet:
        if LEGACY in a.data:
            a.data[contact.CONFIG_KEY] = a.data[LEGACY]
            for f in a.animation_data.drivers:
                f.driver.expression = f.driver.expression.replace('model_foot_contact(', 'bobs_rig_contact(')
            contact.register()
        else:
            contact.build_model(a, {s: tuple(m[r] for r in ('foot', 'toe', 'shin', 'thigh'))
                                    for s, m in maps.items()})
        for side, m in maps.items():
            if state['old_contact']:
                label = 'Left' if side == 'L' else 'Right'
                con = next(c for c in a.pose.bones[m['foot']].constraints if c.type == 'COPY_TRANSFORMS')
                a.data['IK Foot ' + label] = float(con.influence)
            ctrl = a.pose.bones['IK_Foot.' + side]
            state['old_contact_control'][ctrl.name] = ctrl.get('Contact', 1.)
            if state['old_contact']:
                a.data['IK Foot/Toe Floor'] = float(ctrl.get('Contact', 1.))
            drive(a, ctrl, '["Contact"]', 'IK Foot/Toe Floor')
            label = 'Left' if side == 'L' else 'Right'
            for name in (m['foot'], m['toe'], m['shin']):
                for con in a.pose.bones[name].constraints:
                    if con.name.startswith('Foot contact'):
                        drive(a, con, 'influence', 'IK Foot ' + label)
                        # Existing adopted constraints are retained and restored on removal.
                        if con.name in state['original_bones'][name]['constraints']:
                            state.setdefault('adopted_constraints', []).append([name, con.name, con.influence])
            ik = next(c for c in a.pose.bones[m['shin']].constraints if c.type == 'IK')
            state.setdefault('old_ik_stretch', []).append([m['shin'], ik.name, ik.use_stretch])
            ik.use_stretch = True
    if a.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    a.data.use_mirror_x = False
    bpy.ops.object.mode_set(mode='EDIT')
    eb = a.data.edit_bones
    created = []
    def new(name, matrix, length, parent=None, deform=False):
        b = eb.new(name)
        b.head, b.tail = Vector((0, 0, 0)), Vector((0, max(.001, length), 0))
        b.matrix, b.length = matrix, max(.001, length)
        b.use_deform = deform
        if parent:
            b.parent = eb[parent]
        created.append(name)
        return b
    def at(position):
        return Matrix.Translation(position)
    chains = {}
    for side, m in maps.items():
        if settings.build_arms:
            hand = eb[m['hand']]
            length = (eb[m['upper_arm']].length + eb[m['forearm']].length) * .2
            new('HandIK.' + side, at(hand.head), length)
            target = hand.matrix.copy()
            target.translation = hand.tail
            new('BR_HandTarget.' + side, target, hand.length * .5, 'HandIK.' + side)
            parent = eb[m['upper_arm']].parent
            for role, part in [('upper_arm', 'UpperArm'), ('forearm', 'Forearm'), ('hand', 'Hand')]:
                source = eb[m[role]]
                name = 'BR_' + part + '.' + side
                new(name, source.matrix.copy(), source.length, parent.name if parent else None)
                chains[source.name] = (name, role, side)
                parent = eb[name]
        if settings.build_feet:
            parent = eb[m['thigh']].parent
            for role, part in [('thigh', 'Thigh'), ('shin', 'Shin')]:
                source = eb[m[role]]
                name = 'BR_' + part + '.' + side
                new(name, source.matrix.copy(), source.length, parent.name if parent else None)
                chains[source.name] = (name, role, side)
                parent = eb[name]
    aims = []
    if settings.build_targets:
        head, neck = eb[settings.head], eb[settings.neck]
        spine = []
        b = neck.parent
        while b and b.name != settings.hips:
            spine.append(b.name)
            b = b.parent
        if b is None:
            raise ValueError('Neck must descend from the mapped hips.')
        forward = sum((Vector(c['forward']) for c in json.loads(a.data[contact.CONFIG_KEY])), Vector()) if settings.build_feet else Vector((0, -1, 0))
        forward.z = 0.
        if forward.length < 1e-6:
            forward = Vector((0, -1, 0))
        forward.normalize()
        distance = max((head.head - eb[settings.hips].head).length * 1.5, .5)
        new('SpineTarget', at(neck.head + forward * distance), distance * .15)
        for n in spine + [settings.neck, settings.head]:
            bone = eb[n]
            for prop, parent in [('Target Spine', 'SpineTarget')] + ([('Target Head', 'SpineTarget')] if n in (settings.neck, settings.head) else []):
                # Track -X; target Z supplies this bone's original local Y as its up direction.
                matrix = bone.matrix @ Matrix.Rotation(-math.pi / 2., 4, 'X')
                matrix.translation = bone.head - bone.matrix.to_3x3().col[0] * distance
                name = 'BR_Aim_' + prop.replace(' ', '') + '_' + n
                new(name, matrix, distance * .05, parent)
                aims.append((n, name, prop))
        state['spine_bones'] = spine
    bpy.ops.object.mode_set(mode='POSE')
    for source, (proxy, role, side) in chains.items():
        original_pose, proxy_pose = a.pose.bones[source], a.pose.bones[proxy]
        proxy_pose.rotation_mode = original_pose.rotation_mode
        rotation_path = ('rotation_quaternion' if original_pose.rotation_mode == 'QUATERNION'
                         else 'rotation_axis_angle' if original_pose.rotation_mode == 'AXIS_ANGLE'
                         else 'rotation_euler')
        for path in ('location', rotation_path, 'scale'):
            for index in range(len(getattr(original_pose, path))):
                d = proxy_pose.driver_add(path, index).driver
                d.expression = 'v'
                v = d.variables.new()
                v.name, v.type = 'v', 'SINGLE_PROP'
                v.targets[0].id = a
                v.targets[0].data_path = original_pose.path_from_id(path) + '[' + str(index) + ']'
        arm = role in ('upper_arm', 'forearm', 'hand')
        prop = 'IK Arm ' if arm else 'IK Foot '
        con = a.pose.bones[source].constraints.new('COPY_TRANSFORMS')
        con.name = PREFIX + 'Original Skeleton Control'
        con.target, con.subtarget = a, proxy
        con.owner_space = con.target_space = 'POSE'
        drive(a, con, 'influence', prop + ('Left' if side == 'L' else 'Right'))
        if settings.build_stretch and role != 'hand':
            drive(a, a.pose.bones[proxy], 'ik_stretch',
                  'IK Arm Stretch' if arm else 'IK Foot Stretch', '.1*v')
    if settings.build_stretch:
        from . import stretch
        stretch.configure(a, chains)
    if settings.build_feet:
        for side, m in maps.items():
            # The imported leg is driven only by the proxy; retain adopted constraints for removal.
            for con in list(a.pose.bones[m['shin']].constraints):
                if con.type == 'IK' and con.name.startswith('Foot contact'):
                    con.driver_remove('influence')
                    state.setdefault('muted_ik', []).append([m['shin'], con.name, con.mute])
                    con.mute = True
            con = a.pose.bones['BR_Shin.' + side].constraints.new('IK')
            con.name, con.target, con.subtarget = PREFIX + 'Leg IK', a, 'MCH_FootSolve.' + side
            con.chain_count, con.iterations = 2, 500
            con.use_tail, con.use_rotation = True, False
            con.use_stretch = settings.build_stretch
    if settings.build_arms:
        for side, m in maps.items():
            con = a.pose.bones['BR_Hand.' + side].constraints.new('IK')
            con.name, con.target, con.subtarget = PREFIX + 'Hand IK', a, 'BR_HandTarget.' + side
            con.chain_count, con.iterations = 3, 500
            con.use_tail = con.use_rotation = True
            con.use_stretch = settings.build_stretch
            con.weight = con.orient_weight = 1.
            a.pose.bones['HandIK.' + side].rotation_mode = 'XYZ'
    for bone, target, prop in aims:
        con = a.pose.bones[bone].constraints.new('DAMPED_TRACK')
        con.name, con.target, con.subtarget = PREFIX + prop, a, target
        con.track_axis = 'TRACK_NEGATIVE_X'
        con.owner_space = con.target_space = 'POSE'
        drive(a, con, 'influence', prop)
        controller = 'SpineTarget'
        a.pose.bones[controller].lock_rotation = (True, True, True)
        a.pose.bones[controller].lock_scale = (True, True, True)
    # Tag only constraints introduced by this operation.
    for name, old in state['original_bones'].items():
        for con in a.pose.bones[name].constraints:
            if con.name not in old['constraints'] and not con.name.startswith(PREFIX):
                con.name = PREFIX + con.name
    organize(a, maps, settings, state, chains)
    if settings.build_feet:
        from . import feet_ik
        feet_ik.configure(a, maps, state)
        from . import multi_toe
        multi_toe.configure(a, maps, state)
    a.data.use_mirror_x = state['mirror']
    a.show_in_front = True
    a.update_tag()
    a.data.update_tag()
    bpy.context.view_layer.update()
    # Capture generated objects for clean removal (custom shapes are otherwise unlinked).
    state['shape_objects'] = [p.custom_shape.name for p in a.pose.bones
        if p.name not in state['original_bones'] and p.custom_shape]


def organize(a,maps,settings,state,chains=None):
    layout=[('Legs',None),('Feet_IK','Legs'),('Feet Floor','Legs'),('Spine',None),('Spine Target','Spine'),('Arms',None),('Hands_IK','Arms'),('Fingers',None),('Garbage',None),('RigBones','Garbage')]
    groups={}
    for name,parent in layout:
        c=a.data.collections_all.get(name)
        if c is None:c=a.data.collections.new(name)
        c.parent=groups[parent] if parent else None
        groups[name]=c
    assignment={}
    for side,m in maps.items():
        for role in ('thigh','shin','foot','toe'):assignment[m[role]]='Legs'
        for role in ('upper_arm','forearm','hand'):assignment[m[role]]='Arms'
    assignment[settings.hips]='Legs'
    for n in state.get('spine_bones',[])+[settings.neck,settings.head]:assignment[n]='Spine'
    for b in a.data.bones:
        n=b.name;low=n.lower()
        if n.startswith(('IK_Foot.','IKfoot.','IKToeRoll.')):group='Feet_IK'
        elif n.startswith(('HandIK.','IK_Hand.')):group='Hands_IK'
        elif n in ('Ground','Floor','Floor.001'):group='Feet Floor'
        elif n in ('SpineTarget','HeadTarget'):group='Spine Target'
        elif n.startswith(('MCH_','BR_')):group='Garbage'
        elif n.startswith('H_') or low.endswith(('_eff','_offset')):group='RigBones'
        elif n in assignment:group=assignment[n]
        elif 'finger' in low or any(s in low for s in ('thumb','index','middle','ring','pinky')):group='Fingers'
        elif low.startswith(('clavicle','shoulderpad')):group='Arms'
        elif low in ('legc','pelvis','hips'):group='Legs'
        else:group='RigBones'
        for c in list(b.collections):c.unassign(b)
        groups[group].assign(b)
        if group in ('Feet_IK','Hands_IK','Spine Target'):
            b.display_type='OCTAHEDRAL';b.color.palette='THEME04';a.pose.bones[b.name].color.palette='THEME04'
    for c in reversed(list(a.data.collections_all)):
        if c.name not in groups:a.data.collections.remove(c)
    for name,c in groups.items():c.is_visible=name not in ('Garbage','RigBones')
    # Arrange roots in the animator's usual order.
    roots=['Legs','Spine','Arms','Fingers','Garbage']
    for index,name in enumerate(roots):
        current=list(a.data.collections).index(groups[name]);a.data.collections.move(current,index)
    a.data.collections.active=groups['Legs']
    return groups

def remove(a):
    require_offset_finished(a)
    state = json.loads(a.data[STATE])
    old_drivers = {(p, i): expression for p, i, expression in state['drivers']}
    if a.animation_data:
        for f in list(a.animation_data.drivers):
            key = (f.data_path, f.array_index)
            if key in old_drivers:
                f.driver.expression = old_drivers[key]
            else:
                try:
                    a.driver_remove(f.data_path, f.array_index)
                except TypeError:
                    a.driver_remove(f.data_path)
    # Recreate imported collection names when undoing the organized control rig.
    for group in state['collections']:
        if a.data.collections_all.get(group) is None:
            a.data.collections.new(group)
    for name, old in state['original_bones'].items():
        pb = a.pose.bones.get(name)
        if not pb:
            continue
        for con in list(pb.constraints):
            if con.name not in old['constraints']:
                pb.constraints.remove(con)
        pb.bone.use_deform = old['deform']
        pb.ik_stretch = old['stretch']
        if old['display'] and hasattr(pb.bone, 'display_type'):
            pb.bone.display_type = old['display']
        pb.bone.color.palette = old['color']
        for c in list(pb.bone.collections):
            c.unassign(pb.bone)
        for group in old['collections']:
            collection = a.data.collections_all.get(group)
            if collection:
                collection.assign(pb.bone)
    for bone, name, value in state.get('adopted_constraints', []):
        con = a.pose.bones[bone].constraints.get(name)
        if con:
            con.influence = value
    for bone, name, value in state.get('muted_ik', []):
        con = a.pose.bones[bone].constraints.get(name)
        if con:
            con.mute = value
    for bone, name, value in state.get('old_ik_stretch', []):
        con = a.pose.bones[bone].constraints.get(name)
        if con:
            con.use_stretch = value
    for name, value in state.get('old_contact_control', {}).items():
        if name in a.pose.bones:
            a.pose.bones[name]['Contact'] = value
    bpy.context.view_layer.objects.active = a
    if a.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.mode_set(mode='EDIT')
    for name in state['generated']:
        if name in a.data.edit_bones:
            a.data.edit_bones.remove(a.data.edit_bones[name])
    bpy.ops.object.mode_set(mode='POSE')
    for key in SLIDERS + CHECKS:
        if key in state['properties']:
            a.data[key] = state['properties'][key]['value']
            ui = state['properties'][key]['ui'].copy()
            ui.pop('subtype', None)
            try:
                a.data.id_properties_ui(key).update(**ui)
            except TypeError:
                pass
        elif key in a.data:
            del a.data[key]
    if contact.CONFIG_KEY in a.data:
        del a.data[contact.CONFIG_KEY]
    for name in state.get('shape_objects', []):
        shape = bpy.data.objects.get(name)
        if shape and shape.users == 0:
            mesh = shape.data
            bpy.data.objects.remove(shape)
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
    for c in reversed(list(a.data.collections_all)):
        if c.name not in state['collections'] and len(c.bones) == 0:
            a.data.collections.remove(c)
    for name, visible in state.get('collection_visibility', {}).items():
        collection = a.data.collections_all.get(name)
        if collection:
            collection.is_visible = visible
    a.data.use_mirror_x, a.show_in_front = state['mirror'], state['show_in_front']
    del a.data[STATE]
    a.update_tag()
    bpy.context.view_layer.update()
    contact.register()


def match_controls(a):
    state = json.loads(a.data[STATE])
    for side, m in state['mapping'].items():
        for source, control in [(m['foot'], 'IK_Foot.' + side), (m['hand'], 'HandIK.' + side)]:
            if source in a.pose.bones and control in a.pose.bones:
                pb = a.pose.bones[source]
                delta = pb.matrix @ pb.bone.matrix_local.inverted()
                q = delta.to_quaternion()
                a.pose.bones[control].matrix = Matrix.LocRotScale(pb.matrix.translation, q, Vector((1, 1, 1)))
    a.update_tag()
    bpy.context.view_layer.update()


def recalibrate(a):
    from . import multi_toe
    multi_toe.configure(a)
    configs = json.loads(a.data[contact.CONFIG_KEY])
    for config in configs:
        if config.get('toes'):
            from . import multi_toe
            multi_toe.calibrate(a, config, config['toe_bones'])
            continue
        fn, tn = config['source_foot'], config['source_toe']
        points = []
        for obj in bound_meshes(a):
            transform = a.matrix_world.inverted() @ obj.matrix_world
            for vertex in obj.data.vertices:
                weights = {obj.vertex_groups[g.group].name: g.weight for g in vertex.groups}
                total = weights.get(fn, 0.) + weights.get(tn, 0.)
                if total > .99:
                    points.append((transform @ vertex.co, weights.get(tn, 0.) / total))
        if not points:
            raise ValueError('No weighted foot surface: ' + fn)
        forward = Vector(config['forward'])
        toe_floor = min((p.z for p, w in points if w > .7), default=None)
        if toe_floor is None:
            raise ValueError('Toe weights are missing: ' + tn)
        ball = Vector(config['ball'])
        patch = [i for i, (p, w) in enumerate(points) if w > .5
                 and (p - ball).dot(forward) > a.data.bones[tn].length * .15
                 and p.z < toe_floor + config['size'] * .035]
        if not patch:
            raise ValueError('Cannot identify the toe sole: ' + tn)
        config['points'] = [(list(p), w) for p, w in points]
        config['front_patch'] = patch
    a.data[contact.CONFIG_KEY] = json.dumps(configs, separators=(',', ':'))
    contact.register()
    a.update_tag()
    bpy.context.view_layer.update()




def combine_aim_controls(a):
    """Share one animator control; preserve per-bone aligned aim helpers."""
    state = json.loads(a.data[STATE])
    if 'SpineTarget' not in a.data.bones:
        return
    if 'HeadTarget' in a.data.bones:
        bpy.ops.object.mode_set(mode='EDIT')
        old = a.data.edit_bones['HeadTarget']
        for b in list(a.data.edit_bones):
            if b.parent == old:
                matrix = b.matrix.copy()
                b.parent = a.data.edit_bones['SpineTarget']
                b.matrix = matrix
        a.data.edit_bones.remove(old)
        bpy.ops.object.mode_set(mode='POSE')
        if a.animation_data:
            for fcurve in a.animation_data.drivers:
                for variable in fcurve.driver.variables:
                    for target in variable.targets:
                        if target.bone_target == 'HeadTarget':
                            target.bone_target = 'SpineTarget'
        state['generated'] = [n for n in state['generated'] if n != 'HeadTarget']
        a.data[STATE] = json.dumps(state)
    p = a.pose.bones['SpineTarget']
    p.custom_shape = None
    p.bone.display_type = 'OCTAHEDRAL'
    p.bone.color.palette = p.color.palette = 'THEME04'
    a.update_tag()
    bpy.context.view_layer.update()



def fix_target_influences(a):
    """The target sliders control influence independently of control position."""
    count=0
    for p in a.pose.bones:
        for con in p.constraints:
            if con.name in ('BR | Target Spine','BR | Target Head'):
                drive(a,con,'influence',con.name[len(PREFIX):])
                count+=1
    a.update_tag()
    bpy.context.view_layer.update()
    return count


def require_offset_finished(a):
    from . import animation_offset
    session=animation_offset._ACTIVE
    if session is not None and session.obj==a:
        raise ValueError('Apply or discard Animation Offset before changing the rig or its animation.')
