BOB'S RIG 0.2.3 - FREE BLENDER EXTENSION

INSTALLATION
Requires Blender 5.2 or newer; tested in Blender 5.2.2 LTS on Windows.
1. Disable the old legacy Bob's Rig add-on before enabling this extension.
   They provide the same controls and must not be enabled together.
2. Open Preferences > Get Extensions > menu > Install from Disk.
3. Select bobs_rig-0.2.3.zip and enable the extension.
4. Select your armature and open the Bob's Rig sidebar in the 3D View.

Existing character rigs are not rebuilt by installation. Their saved bone
names and rig data remain compatible; save a backup before rebuilding rigs.
Bone detection is a starting point: check the mapping before building.
Removing arbitrary older control rigs requires inspection and is not automatic.

FREE AND OPEN SOURCE
Copyright (C) 2026 King Bob. Licensed under GPL-3.0-or-later; see LICENSE.
You may use, modify, and redistribute this extension under those terms.
The extension is supplied without warranty. Character models, animations,
and project files are not included in this package.

KNOWN LIMITATIONS
Floor calibration currently omits vertices whose combined foot/toe weights
are below 99 percent. Heels blended with shin weights may need calibration
improvements. Deformation shear is approximated during game-skeleton baking.
Unusual skeletons can require manual mapping; full pose testing is advised.
This package does not include a hosted update service or an update button.

A custom game-animation control rig around the original skeleton.
The add-on does not rename, reparent, reorient, or replace imported bones.
Original deform flags, scale inheritance, and mesh vertex groups remain intact.
All added controls and mechanism bones are nondeforming.


BUILD
1. Select the character armature and click Detect Bones.
2. Review Left/Right foot, toe, shin, thigh, hand, forearm, upper-arm mappings.
   Assign hips, neck, and head. Names can be edited manually in the menu.
3. Choose the parts to build, then click Build Bob's Rig.
4. New IK and target sliders default to zero; stretch checkboxes default off.
   On an existing compatible Mario foot rig, current foot enable values are
   retained to preserve its pose; the reset defaults are still zero.
5. Match Controls to Animation bakes controls across the active animation range.
   Arm/leg IK is temporarily disabled and restored; current spine/head aiming
   is preserved when sampling the hands.
   Delete Control Rig Keyframes clears generated bone keys from the active action.

CONTROLS
IK Arm Left / Right     Blend hand IK on each arm.
IK Arm Stretch          Allow the arm control chains to stretch (0.1 IK stretch).
IK Foot Left / Right    Blend the leg/foot control rig on each side.
IK Foot Stretch         Allow the leg control chains to stretch.
IK Foot/Toe Floor       Blend automatic toe/heel/side ground protection.
Target Spine / Head    Influence of the aligned aim-target helpers.

Move and rotate IK_Foot.L/R for feet. Use HandIK.L/R for hands.
Move the single blue SpineTarget control for both spine and head aiming.
The separate influence sliders remain available. Hidden offset targets align
with each original bone. Spine/head influence follows its slider even when
the shared target is at its original position.
Hand and foot controls are blue; hand controls are enlarged for selection.
With stretch off, unreachable foot controls leave the feet at the leg reach limit.
With stretch on, only limb length scales; animated baseline width is preserved.
Ground is a square control at the character armature origin. Move or tilt it to define the shared plane.
Foot Tuning exposes the sideways Toe Bank Limit (default 30 degrees) and the
Lift Release distance. Recalibrate Feet from Rest Mesh after editing the rest
mesh or foot/toe weights. Recalibration changes contact data, not the skeleton.

Collections: Legs > Feet_IK / Feet Floor; Arms > Hands_IK; Spine > Spine Target;
Fingers; Garbage. Control bones are octahedral; mechanisms stay hidden in Garbage.
Imported helper bones keep their parents, constraints, and weights.

GAME ANIMATION BAKE
1. Finish the animation and Apply or Discard any active Animation Offset session.
2. Set Start / End / Step. Step 1 samples every frame.
3. Click Bake Game Skeleton. This bakes the original game bones IN PLACE on the
   existing armature; it creates no skeleton or collection.
4. The new active Action retains added-bone animation and replaces only original
   game-bone transform channels with the sampled motion. Added controls/helpers,
   their constraints, drivers, weights and rest settings are left untouched.
Imported deformation helpers whose original constraints depend only on game
bones retain their original curves and constraints, and are verified against
the pre-bake motion along with the explicitly baked bones.
After a successful bake, all rig sliders reset to zero and both stretch
checkboxes turn off. Animated slider channels are disabled in a copied data
Action so they stay off while scrubbing; their original action is retained.
5. Constraints and direct transform drivers on the original baked bones are muted
   so they cannot override the bake. The previous Action remains as a backup.
   Blender Undo restores the pre-bake setup. The skeleton's original names,
   parents, rest transforms, deform flags and scale inheritance are preserved.
6. Use your normal game exporter and original-bone filtering. Added bones remain
   in the working armature; this button does not write an FBX file.
The bake verifies the original bones against their evaluated poses at the sample
frames. Shear is approximated as location, rotation and scale, like a normal visual
bake. The completion message reports when approximation was needed. Invalid
transforms or other bake failures still roll back. Active NLA strips must be baked or muted first.

REMOVE / REBUILD
Remove Control Rig restores the prior bone collections and driver expressions,
removes only add-on-generated bones and controls, and leaves original weights
and actions intact. Bake first if you need to retain control-rig animation after
removing controls. Removal is undoable. A second build on the same Bob's Rig
armature is refused to prevent duplicate control rigs.

FIRST-RELEASE SCOPE
Tested on Mario's original Smash skeleton and the existing Mario foot setup,
plus a renamed Mixamo-style variant with vertical toe bone axes. Tests include
animated game-copy baking, source skeleton/weights preservation, stretch
switches, aligned targets, registration, and removal/rebuild restoration.
Further real-character testing is still needed before calling this universal.

Supported baseline: editable, single-user armature data; a direct thigh > shin >
foot > toe chain and upper arm > forearm > hand chain; one toe bone per foot;
upright armature-local Z; a shared ground plane. Heel/sole contacts are inferred
from vertices predominantly weighted to the foot/toe pair. An arbitrary terrain
mesh, multi-segment toe rigs, and automatic control animation retargeting are
not part of v0.1. Existing unrelated IK setups must be inspected before wrapping.
The game bake is sampled at the requested frame step; validate your export in
your target engine with its normal exporter settings.

If Blender blocks scripted drivers, allow execution only for your own trusted
rig file. The add-on does not change global Python execution preferences.

ANIMATION OFFSET (integrated editing tool)
Select one animated object in Object Mode or animated bones in Pose Mode,
then click Offset Animation. No control rig is required.
Show Offsets Only follows editor switches between the Timeline, Dope Sheet
and Graph Editor. Show All Channels restores each previous search.
Use G / R / S in the viewport to adjust their animation. X / Y / Z constrains
an axis; Shift gives fine control and numeric input is supported. Apply keeps
the offset action; Discard returns to the original action. The source action
is retained as a backup. Before inserting any offset keys, transforms offset the
whole animation. Native viewport transform tools and G / R / S are supported.
K opens the channel key menu. I immediately inserts location, rotation, and
scale offset keys at the current frame. After entering manual keying, changes
remain unkeyed previews until you insert a key; key them before scrubbing.
The separate Auto Key button enables automatic offset keys for every bone you
edit, including bones selected later. It does not key the whole skeleton just
by enabling the switch. Without Auto Key, use I or K to commit individual keys.
Offset mode temporarily darkens/tints the viewport and restores it on exit;
render lighting and the scene World are unchanged.
Only this editing session uses the offset shortcuts. Normal bone selection and
viewport navigation remain Blender-owned. The tool requires an active Action
with Replace blending at full influence; bake or mute NLA tracks first.
Euler and quaternion rotations are supported; axis-angle and driven transform
channels are rejected. Offset editing does not change bone names or mesh weights.


MULTIPLE TOES
Feet may have several toe branches, including rear-facing toes. The builder
automatically includes original toe/claw/digit bones below each mapped foot.
Each joint uses its own rest direction, parent pivot, and existing mesh weights;
all share the foot IK control and floor slider. Original bones and weights are
unchanged. Recalibrate Feet also upgrades an existing single-toe setup.
For custom naming, set a foot config's toe_bones list before recalibration.
The existing single-toe solver is retained for ordinary one-toe feet.

Toe chains distribute bending through successive joints using their joint/skin
distances. Sibling branches release floor contact independently; the shared
base follows the contact of its subtree. No original joints are reparented.
