# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 King Bob

import bpy
import json
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, StringProperty, PointerProperty, IntProperty
from . import rig, contact, animation_offset, stretch, feet_ik
from .export import bake_game_skeleton


class BOBRIG_Settings(bpy.types.PropertyGroup):
    build_feet: BoolProperty(name='Feet and toe contact', default=True)
    build_arms: BoolProperty(name='Hand IK', default=True)
    build_stretch: BoolProperty(name='Stretch controls', default=True,
        description='Stretch the nondeforming control chains; original weights and bone settings stay intact')
    build_targets: BoolProperty(name='Spine and head targets', default=True)
    hips: StringProperty(name='Hips')
    neck: StringProperty(name='Neck')
    head: StringProperty(name='Head')
    show_mapping: BoolProperty(name='Bone mapping', default=True)
    show_tuning: BoolProperty(name='Foot tuning', default=False)
    frame_start: IntProperty(name='Start', default=1)
    frame_end: IntProperty(name='End', default=60)
    step: IntProperty(name='Step', default=1, min=1, max=10)


for side in ('l', 'r'):
    for role in rig.ROLES:
        BOBRIG_Settings.__annotations__[role + '_' + side] = StringProperty(name=role.replace('_', ' ').title())


class BOBRIG_OT_Detect(bpy.types.Operator):
    bl_idname = 'bobs_rig.detect'
    bl_label = 'Detect Bones'
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a:
            self.report({'ERROR'}, 'Select the character armature.')
            return {'CANCELLED'}
        rig.detect(a, a.bobs_rig)
        a.bobs_rig.frame_start = context.scene.frame_start
        a.bobs_rig.frame_end = context.scene.frame_end
        self.report({'INFO'}, 'Review the mappings, then build.')
        return {'FINISHED'}


class BOBRIG_OT_Build(bpy.types.Operator):
    bl_idname = 'bobs_rig.build'
    bl_label = "Build Bob's Rig"
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a:
            self.report({'ERROR'}, 'Select an armature.')
            return {'CANCELLED'}
        try:
            rig.build(a, a.bobs_rig)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, 'Rig created. Enable IK using the sliders; original skeleton and weights are preserved.')
        return {'FINISHED'}


class BOBRIG_OT_Remove(bpy.types.Operator):
    bl_idname = 'bobs_rig.remove'
    bl_label = 'Remove Control Rig'
    bl_options = {'REGISTER', 'UNDO'}
    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)
    def execute(self, context):
        a = rig.armature(context)
        if not a or rig.STATE not in a.data:
            return {'CANCELLED'}
        try:
            rig.remove(a)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


class BOBRIG_OT_Match(bpy.types.Operator):
    bl_idname = 'bobs_rig.match'
    bl_label = 'Match Controls to Animation'
    bl_description = 'Temporarily disable rig influence and bake controls on every frame of the source animation'
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a or rig.STATE not in a.data:
            return {'CANCELLED'}
        from .animation_match import match_animation
        try:
            frames, controls = match_animation(a)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f'Baked {controls} controls across {frames} frames. IK settings restored.')
        return {'FINISHED'}


class BOBRIG_OT_DeleteControlKeys(bpy.types.Operator):
    bl_idname = 'bobs_rig.delete_control_keys'
    bl_label = 'Delete Control Rig Keyframes'
    bl_description = 'Delete generated control and solver bone keys from the active animation; preserve original bone keys'
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a or rig.STATE not in a.data:
            return {'CANCELLED'}
        from .animation_match import delete_control_keys
        try:
            count = delete_control_keys(a)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f'Removed {count} control animation channels. Original bone animation preserved.')
        return {'FINISHED'}


class BOBRIG_OT_Bake(bpy.types.Operator):
    bl_idname = 'bobs_rig.bake_export'
    bl_label = 'Bake Game Skeleton'
    bl_description = 'Bake original game bones in place; added bone channels stay untouched'
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a or rig.STATE not in a.data:
            return {'CANCELLED'}
        s = a.bobs_rig
        try:
            bones, frames = bake_game_skeleton(context, a, s.frame_start, s.frame_end, s.step)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        approximate = json.loads(a.data[rig.STATE])['in_place_bake'].get('approximated_shear_bones', [])
        note = f' Shear approximated on {len(approximate)} bones.' if approximate else ''
        self.report({'INFO'}, f'Baked {bones} original bones across {frames} frames.{note} Sliders reset; previous action retained.')
        return {'FINISHED'}


class BOBRIG_OT_Recalibrate(bpy.types.Operator):
    bl_idname = 'bobs_rig.recalibrate'
    bl_label = 'Recalibrate Feet from Rest Mesh'
    bl_options = {'REGISTER', 'UNDO'}
    def execute(self, context):
        a = rig.armature(context)
        if not a or contact.CONFIG_KEY not in a.data:
            return {'CANCELLED'}
        try:
            rig.recalibrate(a)
        except Exception as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, 'Foot contacts updated from rest mesh and current weights.')
        return {'FINISHED'}


class BOBRIG_PT_Main(bpy.types.Panel):
    bl_label = "Bob's Rig Controls"
    bl_idname = 'BOBRIG_PT_main'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Bob's Rig"
    def draw(self, context):
        layout = self.layout
        a = rig.armature(context)
        if not a:
            layout.label(text='Select a character armature.', icon='ARMATURE_DATA')
            return
        s = a.bobs_rig
        if rig.STATE not in a.data:
            layout.label(text='Original skeleton stays intact.', icon='CHECKMARK')
            layout.operator('bobs_rig.detect', icon='VIEWZOOM')
            for n in ('build_feet', 'build_arms', 'build_stretch', 'build_targets'):
                layout.prop(s, n)
            layout.prop(s, 'show_mapping', icon='TRIA_DOWN' if s.show_mapping else 'TRIA_RIGHT', emboss=False)
            if s.show_mapping:
                for side, label in [('l', 'Left'), ('r', 'Right')]:
                    box = layout.box()
                    box.label(text=label)
                    roles = (('foot', 'toe', 'shin', 'thigh') if s.build_feet else ()) + (('hand', 'forearm', 'upper_arm') if s.build_arms else ())
                    for role in roles:
                        box.prop_search(s, role + '_' + side, a.data, 'bones')
                if s.build_targets:
                    box = layout.box()
                    for role in ('hips', 'neck', 'head'):
                        box.prop_search(s, role, a.data, 'bones')
            layout.operator('bobs_rig.build', icon='ARMATURE_DATA')
            return
        options = json.loads(a.data[rig.STATE])['options']
        for title, controls in [('Arms', ('IK Arm Left', 'IK Arm Right', 'IK Arm Stretch')),
                                ('Feet', ('IK Foot Left', 'IK Foot Right', 'IK Foot Stretch', 'IK Foot/Toe Floor')),
                                ('Targets', ('Target Spine', 'Target Head'))]:
            if not options[{'Arms': 'build_arms', 'Feet': 'build_feet', 'Targets': 'build_targets'}[title]]:
                continue
            box = layout.box()
            box.label(text=title)
            for name in controls:
                box.prop(a.data, '[' + json.dumps(name) + ']', text=name, slider=name not in rig.CHECKS)
        layout.operator('bobs_rig.match', icon='CON_TRACKTO')
        layout.operator('bobs_rig.delete_control_keys', icon='KEYFRAME_HLT')
        offset_box = layout.box()
        offset_box.label(text='Animation Offset')
        animation_offset.draw_controls(offset_box, context)
        layout.prop(s, 'show_tuning', emboss=False, icon='PREFERENCES')
        if s.show_tuning and options['build_feet']:
            layout.operator('bobs_rig.recalibrate', icon='FILE_REFRESH')
            for side in ('L', 'R'):
                p = a.pose.bones.get('IK_Foot.' + side)
                if p:
                    box = layout.box()
                    box.label(text='Foot ' + side)
                    for key in ('Toe Bank Limit', 'Lift Release'):
                        box.prop(p, '[' + json.dumps(key) + ']', text=key)
        box = layout.box()
        box.label(text='Game Animation Export', icon='EXPORT')
        row = box.row(align=True)
        row.prop(s, 'frame_start')
        row.prop(s, 'frame_end')
        box.prop(s, 'step')
        box.operator('bobs_rig.bake_export', icon='ACTION')
        box.label(text='Bakes original bones in place.')
        layout.separator()
        layout.operator('bobs_rig.remove', icon='TRASH')
        layout.label(text="Bob's Rig 0.2.0")


CLASSES = (BOBRIG_Settings, BOBRIG_OT_Detect, BOBRIG_OT_Build, BOBRIG_OT_Remove,
           BOBRIG_OT_Match, BOBRIG_OT_DeleteControlKeys, BOBRIG_OT_Bake, BOBRIG_OT_Recalibrate, BOBRIG_PT_Main)


@persistent
def restore_drivers(_):
    contact.register()
    stretch.register()
    feet_ik.register()


def initialize_drivers():
    contact.register()
    stretch.register()
    feet_ik.register()
    return None


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Object.bobs_rig = PointerProperty(type=BOBRIG_Settings)
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if restore_drivers not in handlers:
            handlers.append(restore_drivers)
    contact.register(load=False)
    stretch.register()
    feet_ik.register()
    if not bpy.app.timers.is_registered(initialize_drivers):
        bpy.app.timers.register(initialize_drivers, first_interval=0.)
    animation_offset.register()


def unregister():
    animation_offset.unregister()
    if bpy.app.timers.is_registered(initialize_drivers):
        bpy.app.timers.unregister(initialize_drivers)
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if restore_drivers in handlers:
            handlers.remove(restore_drivers)
    if hasattr(bpy.types.Object, 'bobs_rig'):
        del bpy.types.Object.bobs_rig
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    bpy.app.driver_namespace.pop('bobs_rig_contact', None)

