# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

"""Hierarchy-aware multi-toe calibration and migration. Original skin weights stay intact."""
import bpy
import json
import inspect
from mathutils import Vector, Matrix
from . import contact


def discover(a, config, original_names):
    primary = a.data.bones[config['source_toe']]
    foot = a.data.bones[config['source_foot']]
    explicit = config.get('toe_bones')
    if explicit:
        names = set(explicit) | {primary.name}
    else:
        names = {primary.name}
        for b in foot.children_recursive:
            if b.name in original_names and b.use_deform and any(t in b.name.lower() for t in ('toe', 'claw', 'digit')):
                names.add(b.name)
        # Include ancestors to preserve every articulation in a toe chain.
        for name in list(names):
            b = a.data.bones[name].parent
            while b and b != foot:
                if b.name not in original_names:
                    raise ValueError('Toe chain leaves the original skeleton: ' + name)
                names.add(b.name)
                b = b.parent
            if b != foot:
                raise ValueError('Toe is not below the mapped foot: ' + name)
    ordered = sorted(names, key=lambda n: (len(a.data.bones[n].parent_recursive), n != primary.name, n))
    if ordered[0] != primary.name:
        raise ValueError('Map a root toe as the primary toe: ' + primary.name)
    return ordered


def calibrate(a, config, names):
    nodes = []
    for name in names:
        bone = a.data.bones[name]
        direction = bone.tail_local - bone.head_local
        direction.z = 0.
        if direction.length < 1e-5:
            # Weighted geometry is more reliable than a display-only bone tail.
            samples = []
            for obj in bpy.data.objects:
                if obj.type != 'MESH' or not any(m.type == 'ARMATURE' and m.object == a for m in obj.modifiers):
                    continue
                group = obj.vertex_groups.get(name)
                if group:
                    xf = a.matrix_world.inverted() @ obj.matrix_world
                    samples += [xf @ v.co for v in obj.data.vertices if any(g.group == group.index and g.weight > .5 for g in v.groups)]
            if samples:
                direction = sum(samples, Vector()) / len(samples) - bone.head_local
                direction.z = 0.
        if direction.length < 1e-5:
            raise ValueError('Cannot determine toe direction: ' + name)
        direction.normalize()
        nodes.append({'bone': name, 'parent': names.index(bone.parent.name) if bone.parent and bone.parent.name in names else -1,
                      'pivot': list(bone.head_local), 'forward': list(direction), 'axes': [1., 0., 0., 0.]})
    surface = []
    for obj in bpy.data.objects:
        if obj.type != 'MESH' or not any(m.type == 'ARMATURE' and m.object == a for m in obj.modifiers):
            continue
        xf = a.matrix_world.inverted() @ obj.matrix_world
        for vertex in obj.data.vertices:
            weights = {obj.vertex_groups[g.group].name: g.weight for g in vertex.groups}
            total = weights.get(config['source_foot'], 0.) + sum(weights.get(n, 0.) for n in names)
            if total > .99:
                surface.append((list(xf @ vertex.co), [weights.get(n, 0.) / total for n in names]))
    if not surface:
        raise ValueError('No weighted multi-toe foot surface: ' + config['source_foot'])
    # Share angular correction along each articulation path. Display bone
    # lengths are often arbitrary on game rigs, so use joint/skin distances.
    for i, node in enumerate(nodes):
        subtree = {i}
        for j in range(i + 1, len(nodes)):
            if nodes[j]['parent'] in subtree:
                subtree.add(j)
        node['patch'] = [k for k, (point, weights) in enumerate(surface)
                         if sum(weights[j] for j in subtree) > .5]
        children = [j for j, child in enumerate(nodes) if child['parent'] == i]
        pivot = Vector(node['pivot'])
        forward = Vector(node['forward'])
        extent = max(((Vector(point)-pivot).dot(forward) for point, weights in surface
                      if sum(weights[j] for j in subtree) > .5), default=a.data.bones[node['bone']].length)
        segment = min(((Vector(nodes[j]['pivot'])-pivot).length for j in children), default=extent)
        share = max(.05, min(1., segment / max(segment, extent, 1e-5))) if children else 1.
        parent_share = nodes[node['parent']]['chain_share'] if node['parent'] >= 0 else 0.
        node['chain_share'] = parent_share + (1. - parent_share) * share
    config['toes'], config['surface'] = nodes, surface
    config['toe_bones'] = names
    return config


def copy_driver(a, source, target, path, index, output):
    curve = target.driver_add(path, index)
    driver = curve.driver
    for var in list(driver.variables):
        driver.variables.remove(var)
    for var in source.driver.variables:
        new = driver.variables.new()
        new.name, new.type = var.name, var.type
        for old_t, new_t in zip(var.targets, new.targets):
            if var.type == 'SINGLE_PROP':
                new_t.id_type = old_t.id_type
            new_t.id = old_t.id
            new_t.data_path = old_t.data_path
            if var.type == 'TRANSFORMS':
                new_t.bone_target = old_t.bone_target
                new_t.transform_type = old_t.transform_type
                new_t.transform_space = old_t.transform_space
                new_t.rotation_mode = old_t.rotation_mode
    expression = source.driver.expression
    # The first two call arguments are uid and output index, regardless of backend.
    parts = expression.split(',', 2)
    driver.expression = parts[0] + ',' + str(output) + ',' + parts[2]


def configure(a, mappings=None, state=None):
    from . import rig, feet_ik, stretch
    rig.require_offset_finished(a)
    state = state or json.loads(a.data[rig.STATE])
    configs = json.loads(a.data[contact.CONFIG_KEY])
    plans = []
    for cfg in configs:
        names = discover(a, cfg, state['original_bones'])
        if len(names) > 1:
            calibrate(a, cfg, names)
            plans.append(cfg)
    if not plans:
        return 0
    # Validate before changing the rig, so unsupported existing constraints remain intact.
    for cfg in plans:
        for node in cfg['toes'][1:]:
            for con in a.pose.bones[node['bone']].constraints:
                if not con.name.startswith('BR | Multi Toe'):
                    raise ValueError('Inspect existing toe constraint before upgrading: ' + node['bone'])
    selected_names = [b.name for b in a.pose.bones if b.select]
    active_name = a.data.bones.active.name if a.data.bones.active else None
    mode = a.mode
    bpy.context.view_layer.objects.active = a
    if mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    mirror = a.data.use_mirror_x
    a.data.use_mirror_x = False
    bpy.ops.object.mode_set(mode='EDIT')
    eb = a.data.edit_bones
    for cfg in plans:
        for i, node in enumerate(cfg['toes'][1:], 1):
            helper = 'MCH_MultiToe_%s.%s' % (i, cfg['side'])
            axes = helper + '_Axes'
            if helper not in eb:
                b = eb.new(helper)
                b.head = node['pivot']
                b.tail = Vector(node['pivot']) + Vector((0, cfg['size'] * .15, 0))
                b.parent = eb[cfg['source_foot']]
                b.use_deform = False
                b = eb.new(axes)
                b.head = (0, 0, 0)
                b.tail = (0, 1, 0)
                b.parent = eb[helper]
                b.use_deform = False
            b = eb[axes]
            b.matrix = eb[node['bone']].matrix.copy()
            b.length = max(.01, eb[node['bone']].length * .3)
    bpy.ops.object.mode_set(mode='POSE')
    a.data.use_mirror_x = mirror
    for cfg in plans:
        primary = a.pose.bones['MCH_ToeSolve.' + cfg['side']]
        src = next(f for f in a.animation_data.drivers if f.data_path == primary.path_from_id('rotation_quaternion'))
        for i, node in enumerate(cfg['toes'][1:], 1):
            helper = a.pose.bones['MCH_MultiToe_%s.%s' % (i, cfg['side'])]
            helper.rotation_mode = 'QUATERNION'
            for j in range(4):
                copy_driver(a, src, helper, 'rotation_quaternion', j, 18 + (i-1)*7 + j)
            for j in range(3):
                copy_driver(a, src, helper, 'location', j, 22 + (i-1)*7 + j)
            bone = a.pose.bones[node['bone']]
            con = bone.constraints.get('BR | Multi Toe') or bone.constraints.new('COPY_TRANSFORMS')
            con.name = 'BR | Multi Toe'
            con.target, con.subtarget = a, helper.name + '_Axes'
            con.owner_space = con.target_space = 'POSE'
            rig.drive(a, con, 'influence', 'IK Foot ' + ('Left' if cfg['side'] == 'L' else 'Right'))
            for n in (helper.name, helper.name + '_Axes'):
                b = a.data.bones[n]
                for collection in list(b.collections):
                    collection.unassign(b)
                a.data.collections_all['Garbage'].assign(b)
                b.display_type = 'STICK'
            a.data.collections_all['Legs'].assign(bone.bone)
    ground = min(min(p[2] for p, weights in cfg.get('surface', cfg['points'])) for cfg in configs)
    for cfg in configs:
        cfg['floor_z'] = ground
    a.data[contact.CONFIG_KEY] = json.dumps(configs)
    state['generated'] = [b.name for b in a.data.bones if b.name not in state['original_bones']]
    state['multi_toe_version'] = 1
    a.data[rig.STATE] = json.dumps(state)
    contact.register()
    # The same solver is embedded for reopening without rebuilding.
    runtime = inspect.getsource(contact) + '\nregister()\n' + inspect.getsource(stretch) + '\nregister()\n' + inspect.getsource(feet_ik.actual_toe_contact) + "\nbpy.app.driver_namespace['bobs_rig_actual_toe']=actual_toe_contact\n"
    text = bpy.data.texts.get('Bobs Rig Driver Runtime.py') or bpy.data.texts.new('Bobs Rig Driver Runtime.py')
    text.clear()
    text.write(runtime)
    text.use_module = True
    for curve in a.animation_data.drivers:
        curve.driver.expression = curve.driver.expression
    a.update_tag()
    bpy.context.view_layer.update()
    for bone in a.pose.bones:
        bone.select = bone.name in selected_names
    if active_name:
        a.data.bones.active = a.data.bones.get(active_name)
    if mode != 'POSE':
        bpy.ops.object.mode_set(mode=mode)
    return sum(len(c['toes']) for c in plans)

