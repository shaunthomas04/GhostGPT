import { useMemo, useRef } from "react";
import { useFrame, useLoader } from "@react-three/fiber";
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

/** The Ghost companion, loaded from /models/ghost.glb (see public/models/README).
 * The model has no baked animations, so motion is driven here: idle float/sway,
 * eye-light pulse, and on "thinking" the shell corners (the model's Tetrahedron*
 * nodes) splay outward from the core like a Ghost scanning.
 * Props are unchanged from the old placeholder: `position`, `scale`, `mode`. */

export type GhostMode = "idle" | "thinking";

interface Props {
  position?: [number, number, number];
  scale?: number;
  mode?: GhostMode;
}

const MODEL_URL = "/models/ghost.glb";
// Normalized model height in world units, before the `scale` prop.
const TARGET_HEIGHT = 0.58;
// The mesh on the core's rear spike — used to auto-derive the model's facing.
const BACK_MESH = "Sphere.001_Material.004_0";

interface Petal {
  node: THREE.Object3D;
  base: THREE.Vector3;
  dir: THREE.Vector3;
}

/** Soft radial glow billboard for the eye. */
function useEyeGlow(): THREE.CanvasTexture {
  return useMemo(() => {
    const size = 128;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d")!;
    const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    g.addColorStop(0, "rgba(140,220,255,0.9)");
    g.addColorStop(0.4, "rgba(80,200,255,0.35)");
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, size, size);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    return texture;
  }, []);
}

function useGhostModel() {
  const gltf = useLoader(GLTFLoader, MODEL_URL);

  return useMemo(() => {
    const scene = gltf.scene;

    // The Sketchfab FBX export ships its own cameras and lights — strip them so
    // they can't fight the scene's lighting.
    const junk: THREE.Object3D[] = [];
    scene.traverse((o) => {
      if ((o as THREE.Camera).isCamera || (o as THREE.Light).isLight) junk.push(o);
    });
    for (const o of junk) o.parent?.remove(o);

    // Material touch-ups: the eye (Material.006) glows on its own, and the main
    // shell surface (Material.002) is forced to white — the export's tint plus
    // our cool scene lighting otherwise reads baby-blue instead of Ghost-white.
    scene.traverse((o) => {
      const mesh = o as THREE.Mesh;
      if (!mesh.isMesh) return;
      const material = mesh.material as THREE.MeshStandardMaterial;
      if (material?.name === "Material.006") {
        material.emissive = new THREE.Color("#6fd2ff");
        material.emissiveIntensity = 1.6;
      } else if (material?.name === "Material.002") {
        material.color.set("#ffffff");
        material.metalness = 0.05;
        material.roughness = 0.6;
        // a touch of self-light to lift the shadowed facets toward white
        material.emissive = new THREE.Color("#8a8f96");
        material.emissiveIntensity = 0.22;
      }
    });

    // Normalize: center the model on its origin and scale it to TARGET_HEIGHT,
    // so the tableau composition doesn't depend on the export's units.
    scene.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(scene);
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const fit = TARGET_HEIGHT / Math.max(size.x, size.y, size.z, 1e-6);

    // Facing: the export bakes an arbitrary orientation, so derive the yaw that
    // puts the core's rear spike behind the model (world -z = away from camera).
    let yaw = 0;
    const backMesh = scene.getObjectByName(BACK_MESH) as THREE.Mesh | undefined;
    if (backMesh) {
      const backCenter = new THREE.Box3().setFromObject(backMesh).getCenter(new THREE.Vector3());
      const backDir = backCenter.sub(center);
      yaw = Math.PI - Math.atan2(backDir.x, backDir.z);
    }
    // In this export the eye sits 90° clockwise from the rear-spike axis
    // (verified visually — see screenshots in the PR/commit).
    yaw -= Math.PI / 2;

    // Shell corners: the Tetrahedron* group nodes. Geometry offsets are baked
    // into the vertices, so each corner's outward direction comes from its mesh
    // bounds pushed through the node's own matrix (→ parent space, core at origin).
    const petals: Petal[] = [];
    scene.traverse((o) => {
      if (!/^Tetrahedron\d/.test(o.name) || o.name.includes("_Material")) return;
      const local = new THREE.Box3();
      for (const child of o.children) {
        const mesh = child as THREE.Mesh;
        if (!mesh.isMesh) continue;
        mesh.geometry.computeBoundingBox();
        local.union(mesh.geometry.boundingBox!);
      }
      if (local.isEmpty()) return;
      const inParent = local.getCenter(new THREE.Vector3()).applyMatrix4(o.matrix);
      if (inParent.lengthSq() < 1e-10) return;
      petals.push({ node: o, base: o.position.clone(), dir: inParent });
    });
    // Splay by a fraction of each corner's distance from the core — unit-independent.
    for (const p of petals) {
      const reach = p.dir.length() * 0.3;
      p.dir.normalize().multiplyScalar(reach);
    }

    return { scene, fit, center, yaw, petals };
  }, [gltf]);
}

export default function GhostDrone({ position = [0, 1.2, 0], scale = 1, mode = "idle" }: Props) {
  const { scene, fit, center, yaw, petals } = useGhostModel();
  const group = useRef<THREE.Group>(null);
  const eyeLight = useRef<THREE.PointLight>(null);
  const glowMat = useRef<THREE.SpriteMaterial>(null);
  const splay = useRef(0);
  const glow = useEyeGlow();
  const basePosition = useMemo(() => new THREE.Vector3(...position), [position]);

  useFrame((state, dt) => {
    const t = state.clock.elapsedTime;
    const thinking = mode === "thinking";

    if (group.current) {
      group.current.position.set(
        basePosition.x,
        basePosition.y + Math.sin(t * 1.3) * 0.05,
        basePosition.z,
      );
      // Face the camera from wherever the tableau anchors the Ghost (screen-left
      // in chat, centered on the gate), resting a touch toward its own left,
      // with only a gentle sway.
      const camera = state.camera;
      const gaze = Math.atan2(
        camera.position.x - basePosition.x,
        camera.position.z - basePosition.z,
      );
      group.current.rotation.y =
        gaze + 0.08 + Math.sin(t * 0.35) * 0.05 + (thinking ? Math.sin(t * 2.2) * 0.25 : 0);
      group.current.rotation.z = Math.sin(t * 0.5) * 0.05;
    }

    // Ease the shell corners out while thinking, back onto the core when idle.
    const target = thinking ? 1 : 0;
    splay.current += (target - splay.current) * (1 - Math.exp(-dt * 6));
    for (const petal of petals) {
      petal.node.position.copy(petal.base).addScaledVector(petal.dir, splay.current);
    }

    const pulse = thinking ? 2.2 + Math.sin(t * 9) * 0.9 : 1.7 + Math.sin(t * 1.6) * 0.25;
    if (eyeLight.current) eyeLight.current.intensity = pulse * 0.25;
    if (glowMat.current) glowMat.current.opacity = 0.25 + pulse * 0.15;
  });

  return (
    <group ref={group} position={position} scale={scale}>
      {/* auto-derived yaw turns the eye toward the camera */}
      <group rotation={[0, yaw, 0]}>
        <group scale={fit} position={center.clone().multiplyScalar(-fit)}>
          <primitive object={scene} />
        </group>
      </group>
      {/* soft halo behind the emissive eye + a faint cyan kiss on the shell */}
      <sprite position={[0, 0, 0.2]} scale={[0.16, 0.16, 1]}>
        <spriteMaterial
          ref={glowMat}
          map={glow}
          transparent
          depthWrite={false}
          blending={THREE.AdditiveBlending}
        />
      </sprite>
      <pointLight ref={eyeLight} position={[0, 0, 0.45]} color="#5accff" distance={1.4} intensity={0.5} />
    </group>
  );
}
