import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

/** The frozen-tundra backdrop, fully procedural — no textures or models:
 *  - sky dome shader: dithered night-to-horizon gradient, in-shader sun with
 *    scattering haze, and slow FBM cloud banks lit warm near the sun
 *  - FBM heightfield terrain: smooth snowfield in the foreground rising into a
 *    ridged mountain ring, vertex-colored by slope (snow → wind-scoured rock)
 *  - a Traveler-like orb hanging over the horizon (the Destiny silhouette)
 *  - a faint teal-violet aurora band high behind the mountains
 *  - angular ice shards mid-distance for depth, plus stars and drifting snow
 *
 *  Everything is deterministic (seeded sin-hash noise, no Math.random at
 *  build time) so the scene is identical between mounts. */

export const REDUCED_MOTION =
  typeof window !== "undefined" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// The sun's place in the sky — shared by the sky shader and GhostScene's key light.
export const SUN_DIRECTION = new THREE.Vector3(70, 56, -230).normalize();

// ── Deterministic noise (TS side, for the terrain) ────────────────────────────

function hash2(ix: number, iy: number): number {
  const s = Math.sin(ix * 127.1 + iy * 311.7) * 43758.5453;
  return s - Math.floor(s);
}

function valueNoise(x: number, y: number): number {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const fx = x - ix;
  const fy = y - iy;
  const ux = fx * fx * (3 - 2 * fx);
  const uy = fy * fy * (3 - 2 * fy);
  const a = hash2(ix, iy);
  const b = hash2(ix + 1, iy);
  const c = hash2(ix, iy + 1);
  const d = hash2(ix + 1, iy + 1);
  return a + (b - a) * ux + (c - a) * uy + (a - b - c + d) * ux * uy;
}

function fbm2(x: number, y: number, octaves: number): number {
  let value = 0;
  let amp = 0.5;
  let freq = 1;
  for (let i = 0; i < octaves; i++) {
    value += amp * valueNoise(x * freq, y * freq);
    freq *= 2.03;
    amp *= 0.5;
  }
  return value;
}

/** Sharp-crested variant for the mountain ring. */
function ridged(x: number, y: number, octaves: number): number {
  let value = 0;
  let amp = 0.55;
  let freq = 1;
  for (let i = 0; i < octaves; i++) {
    const n = 1 - Math.abs(2 * valueNoise(x * freq, y * freq) - 1);
    value += amp * n * n;
    freq *= 2.11;
    amp *= 0.5;
  }
  return value;
}

function smoothstep(edge0: number, edge1: number, x: number): number {
  const t = Math.min(Math.max((x - edge0) / (edge1 - edge0), 0), 1);
  return t * t * (3 - 2 * t);
}

// ── Sky ───────────────────────────────────────────────────────────────────────

const SKY_VERTEX = /* glsl */ `
  varying vec3 vPos;
  void main() {
    vPos = position;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

// Night-blue zenith to icy horizon glare, FBM cloud banks warmed near the sun,
// in-shader sun core + scattering haze, and a touch of dither against banding.
const SKY_FRAGMENT = /* glsl */ `
  uniform vec3 uSunDir;
  uniform float uTime;
  varying vec3 vPos;

  float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
  float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
               mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
  }
  float fbm(vec2 p) {
    float v = 0.0, a = 0.5;
    for (int i = 0; i < 5; i++) { v += a * noise(p); p = p * 2.03 + 17.1; a *= 0.5; }
    return v;
  }

  void main() {
    vec3 dir = normalize(vPos);
    float h = dir.y;

    vec3 zenith = vec3(0.012, 0.022, 0.052);
    vec3 mid = vec3(0.10, 0.17, 0.30);
    vec3 horizon = vec3(0.64, 0.74, 0.86);
    vec3 col = h > 0.22
      ? mix(mid, zenith, smoothstep(0.22, 0.85, h))
      : mix(horizon, mid, smoothstep(-0.04, 0.22, h));

    float sunAmt = max(dot(dir, uSunDir), 0.0);

    // cloud banks: planar-projected FBM, confined to a band above the horizon,
    // cool slate in shadow and warmed where the sun sits behind them
    vec2 uv = dir.xz / max(dir.y + 0.18, 0.12);
    float c = fbm(uv * 1.35 + vec2(uTime * 0.006, uTime * 0.002));
    c = smoothstep(0.44, 0.8, c);
    float band = smoothstep(0.005, 0.07, h) * (1.0 - smoothstep(0.3, 0.55, h));
    vec3 cloudCol = mix(vec3(0.17, 0.23, 0.35), vec3(0.98, 0.85, 0.68), pow(sunAmt, 3.0));
    col = mix(col, cloudCol, c * band * 0.6);

    // sun: small hot disc, tight halo, wide atmospheric haze
    col += vec3(1.0, 0.96, 0.87) * pow(sunAmt, 6000.0) * 2.4;
    col += vec3(0.95, 0.88, 0.78) * pow(sunAmt, 90.0) * 0.4;
    col += vec3(0.55, 0.62, 0.75) * pow(sunAmt, 6.0) * 0.2;

    // dither so the smooth gradients don't band on 8-bit displays
    col += (hash(gl_FragCoord.xy) - 0.5) / 255.0;
    gl_FragColor = vec4(col, 1.0);
  }
`;

function SkyDome() {
  const material = useRef<THREE.ShaderMaterial>(null);
  const uniforms = useMemo(
    () => ({ uSunDir: { value: SUN_DIRECTION }, uTime: { value: 0 } }),
    [],
  );

  useFrame((state) => {
    if (REDUCED_MOTION || !material.current) return;
    material.current.uniforms.uTime.value = state.clock.elapsedTime;
  });

  return (
    <mesh>
      <sphereGeometry args={[290, 32, 24]} />
      <shaderMaterial
        ref={material}
        side={THREE.BackSide}
        depthWrite={false}
        vertexShader={SKY_VERTEX}
        fragmentShader={SKY_FRAGMENT}
        uniforms={uniforms}
      />
    </mesh>
  );
}

// ── Traveler ──────────────────────────────────────────────────────────────────

/** Mottled pale surface for the orb — seeded blotches, no randomness. */
function useTravelerTexture(): THREE.CanvasTexture {
  return useMemo(() => {
    const size = 256;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "#e6ebf2";
    ctx.fillRect(0, 0, size, size);
    for (let i = 0; i < 90; i++) {
      const x = hash2(i, 1) * size;
      const y = hash2(i, 2) * size;
      const r = 4 + hash2(i, 3) * 26;
      const dark = hash2(i, 4);
      ctx.fillStyle = dark > 0.5 ? "rgba(140,152,170,0.16)" : "rgba(255,255,255,0.22)";
      ctx.beginPath();
      ctx.ellipse(x, y, r, r * (0.5 + hash2(i, 5) * 0.5), hash2(i, 6) * Math.PI, 0, Math.PI * 2);
      ctx.fill();
    }
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  }, []);
}

function useGlowTexture(inner: string, outer: string): THREE.CanvasTexture {
  return useMemo(() => {
    const size = 256;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d")!;
    const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    g.addColorStop(0, inner);
    g.addColorStop(0.35, outer);
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, size, size);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  }, [inner, outer]);
}

/** The Destiny silhouette: a vast pale sphere hanging over the horizon,
 * half-lost in the haze, with a soft halo. */
function Traveler() {
  const surface = useTravelerTexture();
  const halo = useGlowTexture("rgba(214,228,246,0.5)", "rgba(150,175,210,0.18)");
  return (
    <group position={[-118, 40, -235]}>
      <mesh>
        <sphereGeometry args={[30, 48, 32]} />
        <meshStandardMaterial
          map={surface}
          roughness={0.92}
          metalness={0}
          emissive="#3d4a5c"
          emissiveIntensity={0.5}
        />
      </mesh>
      <sprite scale={[110, 110, 1]}>
        <spriteMaterial
          map={halo}
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
        />
      </sprite>
    </group>
  );
}

// ── Aurora ────────────────────────────────────────────────────────────────────

const AURORA_VERTEX = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

// Slow teal-to-violet curtains: FBM-warped vertical streaks, faded at the
// band's top and bottom edges.
const AURORA_FRAGMENT = /* glsl */ `
  uniform float uTime;
  varying vec2 vUv;

  float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
  float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
               mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
  }
  float fbm(vec2 p) {
    float v = 0.0, a = 0.5;
    for (int i = 0; i < 4; i++) { v += a * noise(p); p = p * 2.07 + 11.3; a *= 0.5; }
    return v;
  }

  void main() {
    float warp = fbm(vec2(vUv.x * 5.0, vUv.y * 1.5 + uTime * 0.01)) * 1.6;
    float curtain = noise(vec2(vUv.x * 16.0 + warp, uTime * 0.03));
    curtain = curtain * 0.7 + 0.3 * fbm(vec2(vUv.x * 7.0 - uTime * 0.008, vUv.y * 2.0));
    float fade = smoothstep(0.02, 0.3, vUv.y) * (1.0 - smoothstep(0.5, 0.98, vUv.y));
    vec3 col = mix(vec3(0.12, 0.85, 0.62), vec3(0.42, 0.3, 0.9), clamp(vUv.y * 1.4, 0.0, 1.0));
    gl_FragColor = vec4(col, curtain * fade * 0.32);
  }
`;

function Aurora() {
  const material = useRef<THREE.ShaderMaterial>(null);
  const uniforms = useMemo(() => ({ uTime: { value: 0 } }), []);

  useFrame((state) => {
    if (REDUCED_MOTION || !material.current) return;
    material.current.uniforms.uTime.value = state.clock.elapsedTime;
  });

  return (
    <mesh position={[0, 92, 0]}>
      {/* open cylinder sector facing the camera's default view (-z) */}
      <cylinderGeometry args={[200, 200, 75, 48, 1, true, Math.PI * 0.55, Math.PI * 0.9]} />
      <shaderMaterial
        ref={material}
        side={THREE.DoubleSide}
        transparent
        depthWrite={false}
        blending={THREE.AdditiveBlending}
        vertexShader={AURORA_VERTEX}
        fragmentShader={AURORA_FRAGMENT}
        uniforms={uniforms}
      />
    </mesh>
  );
}

// ── Stars ─────────────────────────────────────────────────────────────────────

function Stars({ count = 900 }: { count?: number }) {
  const positions = useMemo(() => {
    const out = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      // Deterministic shell, biased toward the zenith — stars die out toward
      // the bright horizon.
      const theta = hash2(i, 11) * Math.PI * 2;
      const phi = Math.acos(hash2(i, 23) * 0.75);
      const r = 260;
      out[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      out[i * 3 + 1] = r * Math.cos(phi) + 10;
      out[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
    }
    return out;
  }, [count]);

  return (
    <points>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
      </bufferGeometry>
      <pointsMaterial color="#cfe2ff" size={1.1} sizeAttenuation={false} transparent opacity={0.8} depthWrite={false} />
    </points>
  );
}

// ── Snow ──────────────────────────────────────────────────────────────────────

const SNOW_BOX = { x: 24, y: 10, z: 20 } as const;

function Snow({ count = 600 }: { count?: number }) {
  const geometry = useRef<THREE.BufferGeometry>(null);
  const flake = useGlowTexture("rgba(255,255,255,0.9)", "rgba(255,255,255,0.25)");
  const positions = useMemo(() => {
    const out = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      out[i * 3] = (hash2(i, 31) - 0.5) * SNOW_BOX.x;
      out[i * 3 + 1] = hash2(i, 47) * SNOW_BOX.y;
      out[i * 3 + 2] = (hash2(i, 59) - 0.5) * SNOW_BOX.z;
    }
    return out;
  }, [count]);

  useFrame((state, dt) => {
    if (REDUCED_MOTION || !geometry.current) return;
    const attr = geometry.current.attributes.position as THREE.BufferAttribute;
    const arr = attr.array as Float32Array;
    const t = state.clock.elapsedTime;
    for (let i = 0; i < count; i++) {
      arr[i * 3 + 1] -= dt * (0.25 + (i % 5) * 0.06); // fall
      arr[i * 3] += Math.sin(t * 0.6 + i) * dt * 0.12; // drift
      if (arr[i * 3 + 1] < 0) arr[i * 3 + 1] = SNOW_BOX.y;
    }
    attr.needsUpdate = true;
  });

  return (
    <points position={[0, 0, -2]}>
      <bufferGeometry ref={geometry}>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
      </bufferGeometry>
      <pointsMaterial
        map={flake}
        color="#eaf2fb"
        size={0.05}
        transparent
        opacity={0.6}
        depthWrite={false}
      />
    </points>
  );
}

// ── Terrain ───────────────────────────────────────────────────────────────────

const TERRAIN_SIZE = 620;
const TERRAIN_SEGMENTS = 220;

/** FBM heightfield: a smooth wind-rippled snowfield in the foreground rising
 * into a ridged mountain ring, vertex-colored by slope and altitude. */
function useTerrainGeometry(): THREE.PlaneGeometry {
  return useMemo(() => {
    const geometry = new THREE.PlaneGeometry(
      TERRAIN_SIZE,
      TERRAIN_SIZE,
      TERRAIN_SEGMENTS,
      TERRAIN_SEGMENTS,
    );
    geometry.rotateX(-Math.PI / 2);

    const positions = geometry.attributes.position as THREE.BufferAttribute;
    for (let i = 0; i < positions.count; i++) {
      const x = positions.getX(i);
      const z = positions.getZ(i);
      const r = Math.hypot(x, z);

      // gentle dunes plus fine wind-carved sastrugi ripples in the near field
      const rolling = (fbm2(x * 0.025 + 7, z * 0.025 + 3, 5) - 0.5) * 3.4 * smoothstep(3, 16, r);
      const ripples = (fbm2(x * 0.13 + 2, z * 0.13 + 8, 3) - 0.5) * 0.55 * smoothstep(2, 9, r);
      // ridged mountain ring around the field
      const ringMask = smoothstep(85, 165, r) * (1 - smoothstep(250, 308, r));
      const ridge = ridged(x * 0.011 + 5, z * 0.011 + 9, 4);
      const mountains = ringMask * Math.pow(ridge, 1.7) * 66;

      positions.setY(i, rolling + ripples + mountains - 0.35);
    }
    geometry.computeVertexNormals();

    // slope-based coloring: powder snow flats, wind-scoured blue rock on steeps
    const normals = geometry.attributes.normal as THREE.BufferAttribute;
    const colors = new Float32Array(positions.count * 3);
    const snow = new THREE.Color("#e6eefa");
    const rock = new THREE.Color("#48566c");
    const c = new THREE.Color();
    for (let i = 0; i < positions.count; i++) {
      const slope = 1 - normals.getY(i);
      const rockAmt = Math.min(Math.max(slope * 3.0 - 0.12, 0), 1);
      const lift = Math.min(Math.max(positions.getY(i) / 62, 0), 1) * 0.08;
      const tint = 0.95 + 0.05 * valueNoise(positions.getX(i) * 0.08, positions.getZ(i) * 0.08);
      c.copy(snow).lerp(rock, rockAmt * rockAmt).multiplyScalar(tint + lift);
      colors[i * 3] = c.r;
      colors[i * 3 + 1] = c.g;
      colors[i * 3 + 2] = c.b;
    }
    geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    return geometry;
  }, []);
}

function Terrain() {
  const geometry = useTerrainGeometry();
  return (
    <mesh geometry={geometry}>
      <meshStandardMaterial vertexColors roughness={0.96} metalness={0} />
    </mesh>
  );
}

// ── Ice shards ────────────────────────────────────────────────────────────────

// [x, z, height, radius, tiltX, tiltZ] — angular spires catching the sun's rim,
// clustered left and right of the tableau's sight line.
const SHARDS: Array<[number, number, number, number, number, number]> = [
  [-40, -52, 10, 2.6, 0.1, 0.16],
  [-34, -47, 5.5, 1.5, -0.08, 0.3],
  [-46, -58, 7, 1.8, 0.05, -0.1],
  [52, -68, 12, 3.0, 0.14, -0.2],
  [46, -62, 6, 1.7, -0.05, -0.34],
  [-64, -86, 14, 3.6, -0.12, 0.22],
];

function IceShards() {
  return (
    <group>
      {SHARDS.map(([x, z, h, r, tx, tz], i) => (
        <mesh key={i} position={[x, h * 0.32, z]} rotation={[tx, hash2(i, 71) * Math.PI, tz]}>
          <coneGeometry args={[r, h, 5]} />
          <meshStandardMaterial color="#cfe0f2" flatShading roughness={0.4} metalness={0.05} />
        </mesh>
      ))}
    </group>
  );
}

// ── Backdrop ──────────────────────────────────────────────────────────────────

export default function Backdrop() {
  return (
    <group>
      <SkyDome />
      <Stars />
      <Aurora />
      <Traveler />
      <Terrain />
      <IceShards />
      <Snow />
    </group>
  );
}
