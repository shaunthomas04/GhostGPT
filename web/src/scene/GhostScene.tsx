import { Suspense, useMemo, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";
import GhostDrone, { type GhostMode } from "./GhostDrone";
import GuardianHand from "./GuardianHand";

/** The cinematic backdrop: a frozen-tundra look pieced together from placeholder
 * geometry — gradient sky dome, hazy sun, stars, drifting snow, fogged snowfield
 * and distant mountain cones — with the Ghost floating above the Guardian's
 * outstretched hand. All placeholder until real models/skybox art arrive; the
 * composition (hand low in frame, Ghost above it, horizon glow) is the point. */

interface Props {
  mode: GhostMode;
  /** Gate screen centers the tableau; chat mode shifts it left of the dialog panel. */
  centered?: boolean;
}

const REDUCED_MOTION =
  typeof window !== "undefined" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// ── Sky ───────────────────────────────────────────────────────────────────────

const SKY_VERTEX = /* glsl */ `
  varying vec3 vPos;
  void main() {
    vPos = position;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

// Night-blue zenith falling to a bright, hazy horizon (the tundra glare).
const SKY_FRAGMENT = /* glsl */ `
  varying vec3 vPos;
  void main() {
    float h = normalize(vPos).y;
    vec3 zenith = vec3(0.016, 0.027, 0.055);
    vec3 mid = vec3(0.10, 0.17, 0.28);
    vec3 horizon = vec3(0.62, 0.72, 0.83);
    vec3 color = h > 0.25
      ? mix(mid, zenith, smoothstep(0.25, 0.9, h))
      : mix(horizon, mid, smoothstep(-0.05, 0.25, h));
    gl_FragColor = vec4(color, 1.0);
  }
`;

function SkyDome() {
  return (
    <mesh>
      <sphereGeometry args={[280, 24, 16]} />
      <shaderMaterial
        side={THREE.BackSide}
        depthWrite={false}
        vertexShader={SKY_VERTEX}
        fragmentShader={SKY_FRAGMENT}
      />
    </mesh>
  );
}

/** Soft radial glow used for the sun burning through the haze. */
function useGlowTexture(inner: string, outer: string) {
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

function Sun() {
  const texture = useGlowTexture("rgba(255,244,224,0.95)", "rgba(190,205,228,0.35)");
  return (
    <sprite position={[70, 42, -230]} scale={[130, 130, 1]}>
      <spriteMaterial map={texture} transparent depthWrite={false} blending={THREE.AdditiveBlending} />
    </sprite>
  );
}

// ── Particles ─────────────────────────────────────────────────────────────────

function Stars({ count = 700 }: { count?: number }) {
  const positions = useMemo(() => {
    const out = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      // Upper shell only — stars die out toward the bright horizon.
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(Math.random() * 0.75); // bias toward zenith
      const r = 250;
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

const SNOW_BOX = { x: 24, y: 10, z: 20 } as const;

function Snow({ count = 500 }: { count?: number }) {
  const geometry = useRef<THREE.BufferGeometry>(null);
  const flake = useGlowTexture("rgba(255,255,255,0.9)", "rgba(255,255,255,0.25)");
  const positions = useMemo(() => {
    const out = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      out[i * 3] = (Math.random() - 0.5) * SNOW_BOX.x;
      out[i * 3 + 1] = Math.random() * SNOW_BOX.y;
      out[i * 3 + 2] = (Math.random() - 0.5) * SNOW_BOX.z;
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

// Deterministic scatter (no Math.random at render time → stable between mounts).
const MOUNTAINS: Array<[number, number, number, number]> = [
  // [x, z, height, radius]
  [-95, -150, 42, 55],
  [-30, -180, 55, 70],
  [45, -160, 38, 48],
  [110, -140, 60, 75],
  [-160, -110, 30, 45],
  [170, -100, 26, 40],
  [-60, -120, 18, 26],
  [80, -115, 15, 22],
];

function Tundra() {
  return (
    <group>
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, 0, 0]}>
        <circleGeometry args={[280, 48]} />
        <meshStandardMaterial color="#c9d6e4" roughness={0.95} metalness={0} />
      </mesh>
      {MOUNTAINS.map(([x, z, h, r], i) => (
        <mesh key={i} position={[x, h / 2 - 2, z]}>
          <coneGeometry args={[r, h, 5]} />
          <meshStandardMaterial color="#9fb2c6" flatShading roughness={0.9} />
        </mesh>
      ))}
    </group>
  );
}

// ── Camera ────────────────────────────────────────────────────────────────────

function CameraRig() {
  const { camera } = useThree();
  useFrame((state) => {
    if (REDUCED_MOTION) return;
    // Subtle first-person parallax toward the pointer.
    const targetY = -state.pointer.x * 0.045;
    const targetX = state.pointer.y * 0.03;
    camera.rotation.y += (targetY - camera.rotation.y) * 0.06;
    camera.rotation.x += (targetX - camera.rotation.x) * 0.06;
  });
  return null;
}

// ── Scene ─────────────────────────────────────────────────────────────────────

export default function GhostScene({ mode, centered = false }: Props) {
  // Chat mode owns the left third with the tableau; the dialog panel owns the right.
  const anchorX = centered ? 0 : -0.8;

  return (
    <div className="scene" aria-hidden>
      <Canvas
        dpr={[1, 2]}
        camera={{ fov: 55, position: [0, 1.35, 4.2], rotation: [0, 0, 0] }}
        gl={{ antialias: true }}
      >
        <fog attach="fog" args={["#93a9c0", 10, 160]} />
        <hemisphereLight args={["#bdd4ec", "#435062", 0.75]} />
        <directionalLight position={[45, 35, -60]} color="#fff2dd" intensity={1.4} />
        <ambientLight intensity={0.15} />

        <SkyDome />
        <Sun />
        <Stars />
        <Snow />
        <Tundra />

        <GuardianHand position={[anchorX + 0.05, 0.55, 2.7]} scale={1.25} />
        {/* the GLB loads async — the rest of the scene paints immediately */}
        <Suspense fallback={null}>
          {/* gate: higher and a touch smaller so the tableau clears the title copy */}
          <GhostDrone
            position={[anchorX, centered ? 1.52 : 1.38, 2.45]}
            scale={centered ? 1.12 : 1.32}
            mode={mode}
          />
        </Suspense>

        <CameraRig />
      </Canvas>
    </div>
  );
}
