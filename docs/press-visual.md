# PressLine visual guide

The public entry point is `src/pressline/web/templates/login.html`. It keeps
the login and demo forms server rendered. The operator shortcut uses the same
CSRF and return path as the accounts section. The 36-station PRESS01 model
illustrates the default simulator. It does not subscribe to live measurements.

The turret echoes the circular logo and lets visitors connect the sample
station 7 alarm to a physical punch. A tablet cutaway would show the output
but hide the station. A spatial audit trail would explain QA review but skip
the operator's first task. Reusing the same turret for the walkthrough keeps
the page to one WebGL context.

## Adjusting the design

Under `src/pressline/web/static/`, use the following files.

- `css/app.css` contains the shared tokens, typography, application components,
  public layout and responsive rules. The primary layout transitions are at
  1150, 960 and 740 CSS pixels.
- `js/press.js` contains the scene palette, station count, camera tilt,
  pointer range, damping and scroll choreography. The renderer runs on demand.
- `js/turret.js` contains the lathed profiles, instance spacing, shader
  lighting, camera framing and exploded offsets. Dimensions are illustrative.
- `img/press.webp` is a transparent capture of the initial render. After
  changing the geometry or lighting, export the canvas at DPR 2 immediately
  after the first render and resize to 1300 pixels wide, preserving alpha.
  Check the result with reduced motion and WebGL disabled.

## Local dependencies

The application serves all assets under its same-origin CSP. The Python and
Docker builds do not need Node. To reproduce the vendor bundle from the
repository root, run the following in Bash.

```bash
vendor="$PWD/src/pressline/web/static/vendor"
(
  cd "$(mktemp -d)" || exit 1
  npm install --no-save three@0.175.0 esbuild@0.25.5 @fontsource-variable/inter@5.2.5
  echo "export {WebGLRenderer,Scene,Group,OrthographicCamera,Vector2,LatheGeometry,InstancedMesh,ShaderMaterial,Matrix4,Vector3} from 'three'" > subset.js
  node_modules/.bin/esbuild subset.js --bundle --format=esm --minify --outfile="$vendor/three-0.175.0.js"
  cp node_modules/three/LICENSE "$vendor/three-LICENSE.txt"
  cp node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2 "$vendor/inter.woff2"
  cp node_modules/@fontsource-variable/inter/LICENSE "$vendor/inter-LICENSE.txt"
)
```
