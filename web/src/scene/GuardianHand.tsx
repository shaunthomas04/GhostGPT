import { useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

/** Placeholder first-person gloved hand, held out palm-up in the lower corner of
 * frame like the Guardian summoning their Ghost (screenshots/ghost.jpeg). A dark
 * silhouette against the bright tundra: palm nearly flat (we see the heel and
 * curled fingers from behind), forearm running down out of the corner of frame.
 * Swap for a rigged GLTF hand later; only `position` matters to the composition.
 *
 * Local axes before the group rotation: palm-up = +y, fingers point -z (away
 * from the camera), thumb on -x. */

interface Props {
  position?: [number, number, number];
  scale?: number;
}

const GLOVE = { color: "#16181d", roughness: 0.92, metalness: 0.05 } as const;

function Finger({ x, length, curl }: { x: number; length: number; curl: number }) {
  // Two segments so the fingers read as gently cupped, fingertips rising.
  return (
    <group position={[x, 0.03, -0.16]} rotation={[0.35 + curl, 0, 0]}>
      <mesh position={[0, 0, -length / 2]} rotation={[Math.PI / 2, 0, 0]}>
        <capsuleGeometry args={[0.034, length, 4, 10]} />
        <meshStandardMaterial {...GLOVE} />
      </mesh>
      <group position={[0, 0, -length]} rotation={[0.55, 0, 0]}>
        <mesh position={[0, 0, -0.055]} rotation={[Math.PI / 2, 0, 0]}>
          <capsuleGeometry args={[0.03, 0.11, 4, 10]} />
          <meshStandardMaterial {...GLOVE} />
        </mesh>
      </group>
    </group>
  );
}

export default function GuardianHand({ position = [-0.6, 0.5, 2.7], scale = 1 }: Props) {
  const group = useRef<THREE.Group>(null);

  useFrame((state) => {
    const t = state.clock.elapsedTime;
    if (group.current) {
      // The slight unsteadiness of a held-out hand.
      group.current.position.y = position[1] + Math.sin(t * 1.1 + 1.7) * 0.012;
      group.current.rotation.z = -0.08 + Math.sin(t * 0.7) * 0.02;
    }
  });

  return (
    // Palm stays roughly level; a touch of pitch so the cupped fingers show.
    <group ref={group} position={position} rotation={[0.18, 0.32, -0.08]} scale={scale}>
      {/* palm */}
      <mesh rotation={[0.08, 0, 0]}>
        <boxGeometry args={[0.26, 0.06, 0.3]} />
        <meshStandardMaterial {...GLOVE} />
      </mesh>
      {/* heel of the hand, toward the camera */}
      <mesh position={[0, -0.005, 0.13]} rotation={[0.25, 0, 0]}>
        <boxGeometry args={[0.24, 0.07, 0.12]} />
        <meshStandardMaterial {...GLOVE} />
      </mesh>
      {/* fingers, gently cupped upward */}
      <Finger x={-0.09} length={0.14} curl={0.08} />
      <Finger x={-0.03} length={0.17} curl={0} />
      <Finger x={0.03} length={0.16} curl={0.03} />
      <Finger x={0.09} length={0.13} curl={0.1} />
      {/* thumb, rising at the near-left edge */}
      <group position={[-0.15, 0.02, 0.03]} rotation={[0.25, 0.85, 0.5]}>
        <mesh rotation={[Math.PI / 2, 0, 0]}>
          <capsuleGeometry args={[0.036, 0.13, 4, 10]} />
          <meshStandardMaterial {...GLOVE} />
        </mesh>
      </group>
      {/* wrist + forearm running down toward the corner of frame */}
      <mesh position={[0.05, -0.14, 0.34]} rotation={[-1.15, 0.1, -0.25]}>
        <cylinderGeometry args={[0.065, 0.095, 0.5, 14]} />
        <meshStandardMaterial {...GLOVE} />
      </mesh>
      <mesh position={[0.18, -0.38, 0.72]} rotation={[-1.05, 0.1, -0.4]}>
        <cylinderGeometry args={[0.09, 0.13, 0.7, 14]} />
        <meshStandardMaterial {...GLOVE} />
      </mesh>
    </group>
  );
}
