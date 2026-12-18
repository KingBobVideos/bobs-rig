# Bob's Rig

Free Blender extension by King Bob for game animation controls around your existing skeleton.

## Install

Requires Blender 5.2 or newer. Tested on Blender 5.2.2 LTS on Windows.

**[Download Bob's Rig 0.2.3](https://kingbobvideos.github.io/bobs-rig/bobs_rig-0.2.3.zip)**

Disable the old legacy Bob's Rig add-on first. Then open Blender Preferences > Get Extensions > menu > Install from Disk and choose the ZIP.

## Receive updates in Blender

Add this remote repository in Preferences > Get Extensions > Repositories:

```text
https://kingbobvideos.github.io/bobs-rig/index.json
```

Install Bob's Rig from that repository to receive future published updates. A ZIP installed only from disk does not automatically follow this remote repository. Updates do not rebuild existing character rigs.

## Features

- Arm and foot IK with optional length stretching
- Automatic foot and toe floor contact, including multi-toe chains
- Shared spine/head target with calibrated aim helpers
- Match controls to animation
- Animation Offset for a single animated object or pose bones, with manual and automatic keying
- Bake motion onto the existing game skeleton
- Organized bone collections and blue controls

Review bone mappings before building. Skeletons without standard limb joints may need manual setup. Arbitrary older control rigs are not removed automatically.

## Known limitations

- Floor calibration can omit heel vertices blended with shin weights
- Shear is approximated when baking to ordinary bone transforms
- Unusual skeletons and poses require testing
- No in-panel update button is included yet; updates use Blender's extension repository system

See [README.txt](README.txt) for detailed controls and workflow.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). No character models or animations are included.
