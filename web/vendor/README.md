# Vendored Libraries

Served from `/static/vendor/…` via the import map in `web/index.html` so the app works offline. Versions are pinned: to update them, re-copy from the package and verify that every import resolves.

| Library | Version | Source | License |
|---|---|---|---|
| three (`three.module.js`, `three.core.js`, and `three/addons/`) | 0.186.1 | `npm pack three@0.186.1`: `build/` and `examples/jsm/` | MIT (`three/LICENSE`) |
| @pixiv/three-vrm (`three-vrm.module.js`) | 3.5.5 | `npm pack @pixiv/three-vrm@3.5.5`: `lib/` | MIT (`three-vrm/LICENSE`) |
| @pixiv/three-vrm-animation (`three-vrm-animation.module.js`) | 3.5.5 | `npm pack @pixiv/three-vrm-animation@3.5.5`: `lib/` | MIT (`three-vrm/LICENSE`) |
| Mixamo clip loader (`mixamo/`) | 3.5.5 | `pixiv/three-vrm`, tag `v3.5.5`, `packages/three-vrm/examples/humanoidAnimation/` | MIT (`three-vrm/LICENSE`) |
| Lucide (icons: shapes only, copied into `web/components/icons.js`) | 1.70.0 | `lucide-icons/lucide`, version `1.70.0`: each icon's `.svg` (`trash-2`, from `trash.svg`) | ISC (`lucide/LICENSE`) |

Only the used `three` addons are copied:
- `loaders/GLTFLoader.js` and `loaders/FBXLoader.js`;
- their transitive imports: `utils/BufferGeometryUtils.js`, `utils/SkeletonUtils.js`, `libs/fflate.module.js`, `curves/NURBSCurve.js`, and `curves/NURBSUtils.js`.

Both `three-vrm` modules bundle their subpackages and only import `"three"`.

From Lucide only its license (`lucide/LICENSE`, which lists the used icons) is copied: `web/components/icons.js` stores the shapes of those icons as data (`mic`, `rotate-ccw`, `volume-2`, `user`, `play`, `square`, `pencil`, `x`, `chevron-down`, `chevron-up`, `arrow-left`, `trash-2`, `check`, `lightbulb`, `sparkles`, and `plus`). To add one, copy the children of its `.svg` in the same way and list it in `lucide/LICENSE`.
