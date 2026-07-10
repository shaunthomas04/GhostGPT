import { Suspense, useEffect, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import Backdrop, { REDUCED_MOTION, SUN_DIRECTION } from "./Backdrop";
import GhostDrone, { type GhostMode } from "./GhostDrone";

/** The cinematic tableau: the Ghost floating against the procedural
 * frozen-tundra backdrop (see Backdrop.tsx — sky, aurora, FBM terrain, ice
 * shards, snow). This file only composes: lights, fog, camera parallax, and
 * the Ghost placement. */

interface Props {
  mode: GhostMode;
  /** Gate screen centers the tableau; chat mode shifts it left of the dialog panel. */
  centered?: boolean;
}

// ── Camera ────────────────────────────────────────────────────────────────────

function CameraRig() {
  const { camera } = useThree();
  // Track the pointer at the WINDOW level, not via r3f's state.pointer: that one
  // only updates from events on the canvas element, so the parallax froze
  // whenever the mouse was over the dialog panel or any HUD overlay. Same
  // normalized convention as r3f (-1..1, +y = top of screen).
  const pointer = useRef({ x: 0, y: 0 });
  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      pointer.current.x = (e.clientX / window.innerWidth) * 2 - 1;
      pointer.current.y = -((e.clientY / window.innerHeight) * 2 - 1);
    };
    window.addEventListener("pointermove", onMove);
    return () => window.removeEventListener("pointermove", onMove);
  }, []);
  useFrame(() => {
    if (REDUCED_MOTION) return;
    // Subtle first-person parallax toward the pointer (amplitudes kept small —
    // full-screen tracking with the old values read as too much camera).
    const targetY = -pointer.current.x * 0.022;
    const targetX = pointer.current.y * 0.015;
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
        {/* haze color sits between the sky's horizon and mid tones; the far
            plane keeps the mountain ring visible but atmospheric */}
        <fog attach="fog" args={["#8ea6c2", 12, 420]} />
        <hemisphereLight args={["#c2d6ec", "#3f4c60", 0.9]} />
        <directionalLight
          position={SUN_DIRECTION.clone().multiplyScalar(90).toArray()}
          color="#fff0da"
          intensity={1.5}
        />
        <ambientLight intensity={0.12} />

        <Backdrop />

        {/* the GLB loads async — the rest of the scene paints immediately */}
        <Suspense fallback={null}>
          {/* gate: higher and a touch smaller so the tableau clears the title copy */}
          <GhostDrone
            position={[anchorX, centered ? 1.52 : 1.38, 2.45]}
            scale={centered ? 1.25 : 1.45}
            mode={mode}
          />
        </Suspense>

        <CameraRig />
      </Canvas>
    </div>
  );
}
