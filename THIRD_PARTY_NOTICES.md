# Third-Party Notices

Mentora AI bundles the following third-party frontend libraries, icon shapes, and sample 3D avatar assets so the application works offline without a runtime CDN or Node build step. Their respective license texts are preserved in the paths listed below.

## Bundled Libraries & Assets

| Component | Version | Source | License | License File |
|---|---|---|---|---|
| `three` (`three.module.js`, `three.core.js`, and selected `three/addons/`) | 0.186.1 | `npm pack three@0.186.1` | MIT | [`web/vendor/three/LICENSE`](web/vendor/three/LICENSE) |
| `@pixiv/three-vrm` (`three-vrm.module.js`) | 3.5.5 | `npm pack @pixiv/three-vrm@3.5.5` | MIT | [`web/vendor/three-vrm/LICENSE`](web/vendor/three-vrm/LICENSE) |
| `@pixiv/three-vrm-animation` (`three-vrm-animation.module.js`) | 3.5.5 | `npm pack @pixiv/three-vrm-animation@3.5.5` | MIT | [`web/vendor/three-vrm/LICENSE`](web/vendor/three-vrm/LICENSE) |
| Mixamo VRM animation loader (`web/vendor/mixamo/`) | 3.5.5 | `pixiv/three-vrm` (`v3.5.5` `examples/humanoidAnimation/`) | MIT | [`web/vendor/three-vrm/LICENSE`](web/vendor/three-vrm/LICENSE) |
| `Lucide` icon shapes (`web/components/icons.js`) | 1.70.0 | `lucide-icons/lucide` (`1.70.0`) | ISC / MIT | [`web/vendor/lucide/LICENSE`](web/vendor/lucide/LICENSE) |
| `Maya Brooks` sample avatar (`characters/maya/avatar.vrm`, original `Sendagaya_Shino.vrm` by Pixiv Inc.) | VRoid Studio beta sample | `madjin/vrm-samples` | CC0 1.0 Universal | [`characters/maya/LICENSE.txt`](characters/maya/LICENSE.txt) |

For details on which `three` addons and Lucide icon shapes are vendored, see [`web/vendor/README.md`](web/vendor/README.md).

## Python Dependencies & External Tools (Installed Separately)

The following components are not bundled in the repository and are installed separately by the user under their own respective licenses:

- **Python packages (`requirements.txt` and PyTorch):** Installed via `pip` (including `fastapi`, `uvicorn`, `faster-whisper`, `av`, `kokoro`, `soundfile`, `numpy`, `pydantic`, `pytest`, `pytest-asyncio`, `httpx`, `pyyaml`, `phonemizer`, `transformers`, and `torch`). Note that speech and alignment models (such as Whisper, Kokoro, and `facebook/wav2vec2-lv-60-espeak-cv-ft`) are downloaded at runtime from their upstream model hubs under their respective model licenses.
- **External prerequisites:**
  - [`ffmpeg`](https://ffmpeg.org/) (audio processing)
  - [`espeak-ng`](https://github.com/espeak-ng/espeak-ng) (phonemizer backend)
  - [Docker Desktop](https://www.docker.com/products/docker-desktop/) (optional; required for sandboxed programming classes)
  - [Tailwind CSS v4 standalone CLI](https://github.com/tailwindlabs/tailwindcss) (optional; downloaded on demand into `.tools/` and SHA-256 verified by [`scripts/tailwind.py`](scripts/tailwind.py) when rebuilding `web/styles.css`)
