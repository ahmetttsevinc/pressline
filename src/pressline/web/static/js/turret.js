import * as T from "../vendor/three-0.175.0.js";

// Analytic strip lights reflected by turned steel. Local radial coordinates
// keep the concentric machining marks attached to each spinning part.
const vertexShader = `
varying vec3 n,p;
void main(){
 p=position;
 n=normalMatrix*mat3(instanceMatrix)*normal;
 gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);
}`;
const fragmentShader = `
varying vec3 n,p;
uniform vec3 tint;
uniform float ao;
void main(){
 vec3 N=normalize(n);
 float a=atan(N.x,N.z);
 float r=length(p.xz);
 float b=atan(p.x,p.z);
 float side=.57+.29*cos(a*7.+2.)+.13*cos(a*13.-.4)+.09*sin(25.*a)+.05*sin(54.*a);
 side+=.5*smoothstep(.86,1.,cos(11.*a+.6));
 float face=.88+.15*cos(2.*b+.8)+.09*sin(6.*b)+.045*sin(12.*b)+.025*sin(r*470.);
 float l=mix(side,face,smoothstep(.3,.94,N.y));
 l+=.52*pow(max(0.,dot(N,normalize(vec3(-.45,.67,.6)))),9.);
 l*=ao*mix(.45,1.,smoothstep(-.85,.05,N.y));
 float grain=fract(sin(dot(gl_FragCoord.xy,vec2(12.9898,78.233)))*43758.54);
 gl_FragColor=vec4(tint*l+max(0.,l-1.)*.63+(grain-.5)*.035,1.);
}`;
export function createPress(canvas, context, c) {
  const renderer = new T.WebGLRenderer({
    canvas,
    context,
    alpha: true,
    antialias: true,
  });
  const scene = new T.Scene(),
    camera = new T.OrthographicCamera(-3, 3, 3, -3, 0.1, 40);
  camera.position.z = 12;
  const rotor = new T.Group(),
    top = new T.Group(),
    base = new T.Group();
  scene.add(rotor);
  rotor.add(top, base);
  const { steel, cobalt, ink, light, stations } = c;
  const materials = new Map(),
    matrix = new T.Matrix4();
  const mobile = innerWidth < 760;
  function material(color, ao) {
    const key = color + ao;
    if (!materials.has(key))
      materials.set(
        key,
        new T.ShaderMaterial({
          vertexShader,
          fragmentShader,
          uniforms: {
            tint: {
              value: new T.Vector3(
                ...color
                  .slice(1)
                  .match(/../g)
                  .map((v) => parseInt(v, 16) / 255),
              ),
            },
            ao: { value: ao },
          },
        }),
      );
    return materials.get(key);
  }
  function ring(
    parent,
    y,
    r,
    h,
    color = steel,
    ao = 1,
    count = 1,
    distance = 0,
    hole = 0,
  ) {
    const bevel = Math.min(0.028, h * 0.22, r * 0.14, (r - hole) * 0.25);
    const d = h / 2,
      k = bevel;
    const profile = [
      [hole, -d],
      [r - k, -d],
      [r, -d + k],
      [r, d - k],
      [r - k, d],
      [hole + k, d],
      [hole, d - k],
      [hole, -d],
    ];
    const geo = new T.LatheGeometry(
      profile.map(([x, y]) => new T.Vector2(x, y)),
      count === 1 ? 192 : mobile ? 16 : 32,
    );
    const mesh = new T.InstancedMesh(geo, material(color, ao), count);
    for (let i = 0; i < count; i++) {
      const a = (i * Math.PI * 2) / count;
      mesh.setMatrixAt(
        i,
        matrix.makeTranslation(
          distance * Math.sin(a),
          y,
          distance * Math.cos(a),
        ),
      );
    }
    parent.add(mesh);
    return mesh;
  }
  // Die table, skirt, spindle and bearing
  ring(rotor, 0, 2.12, 0.42);
  ring(rotor, -0.08, 2.126, 0.095, cobalt);
  ring(rotor, 0.21, 2.07, 0.012, ink, 1, 1, 0, 2.057);
  ring(rotor, 0.22, 1.49, 0.04, ink);
  ring(rotor, 0.31, 1.44, 0.17, steel, 0.74);
  ring(rotor, 0.51, 1.37, 0.26, cobalt, 0.86);
  ring(rotor, 0.78, 1.38, 0.32, steel, 0.86);
  ring(rotor, 0, 1.07, 2.55, steel, 0.76);
  ring(base, -0.91, 1.98, 0.27, steel, 0.88);
  ring(base, -1.09, 1.9, 0.13, ink);
  ring(base, -1.2, 1.94, 0.14, cobalt);
  ring(base, -1.32, 1.83, 0.1, steel);
  ring(base, -1.4, 1.66, 0.08, ink);
  ring(top, 1.04, 1.99, 0.32);
  ring(top, 1, 1.995, 0.055, ink);
  ring(top, 1.2, 1.98, 0.024, light);
  ring(top, 1.23, 1.49, 0.07, ink);
  ring(top, 1.29, 1.46, 0.12, steel);
  ring(top, 1.35, 1.38, 0.02, ink, 1, 1, 0, 1.367);
  ring(top, 1.36, 1.04, 0.04, ink);
  ring(top, 1.43, 0.99, 0.13, cobalt);
  ring(top, 1.52, 0.96, 0.08, light, 1, 1, 0, 0.57);
  ring(top, 1.47, 0.57, 0.16, ink);
  ring(top, 1.57, 0.77, 0.018, steel, 1, 1, 0, 0.64);
  ring(top, 1.31, 0.56, 0.1, steel, 0.45);
  ring(top, 1.36, 0.36, 0.03, ink);
  ring(top, 1.36, 0.073, 0.035, ink, 1, 12, 1.2);
  ring(top, 1.38, 0.055, 0.026, steel, 1, 12, 1.2);
  ring(top, 1.396, 0.028, 0.012, ink, 1, 12, 1.2);
  const punches = [];
  for (const [parent, parts] of [
    [
      rotor,
      [
        [0.215, 0.145, 0.024, ink],
        [0.24, 0.127, 0.045, steel],
        [0.26, 0.09, 0.02, ink],
      ],
    ],
    [
      top,
      [
        [0.36, 0.059, 0.23, light],
        [0.61, 0.094, 0.34, steel],
        [0.82, 0.125, 0.14, ink],
        [0.85, 0.133, 0.09, light],
        [1.23, 0.14, 0.05, ink],
        [1.34, 0.113, 0.19, steel],
        [1.46, 0.081, 0.11, steel],
        [1.54, 0.131, 0.085, light],
        [1.587, 0.095, 0.012, steel],
      ],
    ],
    [
      base,
      [
        [-0.5, 0.095, 0.55, steel],
        [-0.7, 0.135, 0.15, ink],
        [-0.74, 0.144, 0.08, steel],
        [-0.29, 0.12, 0.16, ink],
      ],
    ],
  ]) {
    for (const [y, r, h, color] of parts) {
      const mesh = ring(parent, y, r, h, color, 1, stations, 1.76);
      // isolate the front punch for the sample fault
      mesh.count = stations - 1;
      mesh.setMatrixAt(
        0,
        matrix.makeTranslation(
          -1.76 * Math.sin((2 * Math.PI) / stations),
          y,
          1.76 * Math.cos((2 * Math.PI) / stations),
        ),
      );
      const single = new T.InstancedMesh(mesh.geometry, mesh.material, 1);
      single.setMatrixAt(0, matrix.makeTranslation(0, y, 1.76));
      parent.add(single);
      punches.push([single, mesh.material]);
    }
  }
  const fault = material("#ff9725", 1);
  return {
    inspect(active) {
      for (const [part, original] of punches)
        part.material = active ? fault : original;
    },
    size(w, h) {
      renderer.setPixelRatio(Math.min(devicePixelRatio, mobile ? 1.5 : 2));
      renderer.setSize(w, h, false);
      camera.left = -3.04;
      camera.right = 3.04;
      camera.top = (3.04 * h) / w;
      camera.bottom = -camera.top;
      camera.updateProjectionMatrix();
    },
    render(angle, open, pitch) {
      rotor.rotation.set(c.tilt + pitch - 0.18 * open, angle, 0);
      rotor.scale.setScalar(1 - 0.29 * open);
      top.position.y = 1.09 * open;
      base.position.y = -1.09 * open;
      renderer.render(scene, camera);
    },
    dispose() {
      scene.traverse((obj) => {
        if (obj.isMesh) {
          obj.geometry.dispose();
          obj.dispose();
        }
      });
      materials.forEach((mat) => mat.dispose());
      renderer.dispose();
    },
  };
}
