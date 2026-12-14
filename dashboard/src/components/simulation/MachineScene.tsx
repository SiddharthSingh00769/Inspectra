"use client";

/**
 * The virtual Inspectra MVP machine, drawn from the simulation state.
 * Units: 1 = 100 mm. Conveyor 400 mm x 50 mm, driven by a 12 V DC motor
 * through a motor driver; a stationary ESP32-CAM on the top frame (no flash
 * LED); a positioning IR sensor near the downstream end of the camera's
 * field of view (stops the conveyor and triggers the capture); an exit IR
 * sensor directly opposite the MG996R reject arm; PASS tray at the end of
 * the belt, FAIL tray behind it. No stepper, encoder or Raspberry Pi.
 * Nothing here decides inspection behaviour: positions come from the
 * controller's phase and the time spent in it.
 */

import { Canvas, useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import { Color, DoubleSide, MathUtils, SRGBColorSpace, TextureLoader, type Group, type Mesh, type MeshStandardMaterial, type Texture } from "three";
import type { SimulationState } from "@/lib/machine-simulation";

type Vec3 = [number, number, number];

// Layout (x along the belt, left to right; y up; z towards the viewer).
export const LAYOUT = {
  beltHalf: 2.0,          // 400 mm belt
  beltWidth: 0.5,         // 50 mm
  baseY: -0.5,            // top of the base plate
  cameraX: -0.3,          // stationary ESP32-CAM
  cameraY: 1.16,          // lens height
  fovHalf: 0.55,          // field of view along the belt: 110 mm
  positionIrX: 0.08,      // downstream side of the field of view, close to the camera
  exitIrX: 1.3,           // directly opposite the reject arm
  servoX: 1.42,           // arm pivot, just downstream of the exit IR
  servoZ: 0.37,           // front side
  armLength: 0.7,
  passTray: [2.6, -0.42, 0] as Vec3,
  failTray: [1.0, -0.13, -0.9] as Vec3,
} as const;
const L = LAYOUT;
const PCB_THICKNESS = 0.016;
const REAR_GAP = [L.failTray[0] - 0.5, L.failTray[0] + 0.5];
const STOP_TRAVEL = 0.02;   // the conveyor stops immediately after the IR trips
const PASS_FLOOR = L.passTray[1] - 0.07;
const FAIL_FLOOR = L.failTray[1] - 0.07;

const COLORS = {
  base: "#7d8996", aluminium: "#a7b3bf", darkMetal: "#3b4654", belt: "#1c2530", cleat: "#2c3a48",
  fr4: "#1f7a46", pad: "#d4a64a", servo: "#111827", arm: "#e5e7eb",
  passTray: "#22c55e", failTray: "#ef4444", irOff: "#3f4a56", irPosition: "#22c55e", irExit: "#f59e0b",
  wire: "#f97316", wire2: "#dc2626",
};

const clamp01 = (value: number) => Math.min(1, Math.max(0, value));
const ease = (value: number) => value * value * (3 - 2 * value);
const lerp = MathUtils.lerp;

function Box({ position, size, color, metal = false, rotation }: { position: Vec3; size: Vec3; color: string; metal?: boolean; rotation?: Vec3 }) {
  return (
    <mesh position={position} rotation={rotation}>
      <boxGeometry args={size} />
      <meshStandardMaterial color={color} metalness={metal ? 0.55 : 0.1} roughness={metal ? 0.35 : 0.7} />
    </mesh>
  );
}

function Cylinder({ position, radius, length, color, rotation = [0, 0, 0], metal = false }: { position: Vec3; radius: number; length: number; color: string; rotation?: Vec3; metal?: boolean }) {
  return (
    <mesh position={position} rotation={rotation}>
      <cylinderGeometry args={[radius, radius, length, 20]} />
      <meshStandardMaterial color={color} metalness={metal ? 0.55 : 0.15} roughness={metal ? 0.35 : 0.6} />
    </mesh>
  );
}

/** A straight wire segment between two points. */
function Wire({ from, to, color = COLORS.wire }: { from: Vec3; to: Vec3; color?: string }) {
  const [x1, y1, z1] = from;
  const [x2, y2, z2] = to;
  const length = Math.hypot(x2 - x1, y2 - y1, z2 - z1);
  // A y-axis cylinder tilted by acos(dy) about x, then turned by atan2(dx, dz) about y.
  const yaw = Math.atan2(x2 - x1, z2 - z1);
  const pitch = Math.acos(Math.max(-1, Math.min(1, (y2 - y1) / (length || 1))));
  return (
    <group position={[(x1 + x2) / 2, (y1 + y2) / 2, (z1 + z2) / 2]} rotation={[0, yaw, 0]}>
      <mesh rotation={[pitch, 0, 0]}>
        <cylinderGeometry args={[0.008, 0.008, length, 6]} />
        <meshStandardMaterial color={color} roughness={0.6} />
      </mesh>
    </group>
  );
}

/** PCB size in scene units: long side along the belt, at most the belt width across. */
export function boardSize(widthMm?: number | null, heightMm?: number | null) {
  const a = widthMm && widthMm > 0 ? widthMm : 60;
  const b = heightMm && heightMm > 0 ? heightMm : 40;
  return { length: Math.max(a, b) / 100, across: Math.min(Math.min(a, b) / 100, L.beltWidth - 0.04) };
}

interface Pose { x: number; y: number; z: number; yaw: number; tilt: number; visible: boolean }
type PoseState = Pick<SimulationState, "phase" | "phaseDuration" | "decision">;

/** Where the PCB is, from the phase and the time spent in it. */
export function boardPose(state: PoseState, elapsed: number, length: number): Pose {
  const t = state.phaseDuration > 0 ? clamp01(elapsed / state.phaseDuration) : 1;
  const y = PCB_THICKNESS / 2;
  const start = -L.beltHalf + 0.05;
  const trip = L.positionIrX - length / 2;               // leading edge reaches the positioning IR
  const stop = L.positionIrX + STOP_TRAVEL - length / 2; // conveyor stopped immediately
  const exitTrip = L.exitIrX - length / 2;               // leading edge reaches the exit IR
  const exitStop = L.exitIrX + STOP_TRAVEL - length / 2;
  const pose: Pose = { x: stop, y, z: 0, yaw: 0, tilt: 0, visible: true };
  switch (state.phase) {
    case "idle":
      return { ...pose, visible: false };
    case "feeding":
      return { ...pose, x: lerp(start, trip, t) };
    case "positioning":
      return { ...pose, x: lerp(trip, stop, 1 - (1 - t) * (1 - t)) };
    case "capturing": case "inspecting": case "result": case "attention":
      return pose;
    case "transporting":
      return state.decision === "FAIL"
        // FAIL: the conveyor runs until the exit IR trips, then stops.
        ? { ...pose, x: lerp(stop, exitTrip, ease(t)) }
        // PASS: accelerate and keep running past the exit IR.
        : { ...pose, x: lerp(stop, exitTrip, t < 0.25 ? (2 * t * t) / 0.875 : (t - 0.125) / 0.875) };
    case "sorting":
      if (state.decision === "FAIL") {
        // Conveyor stopped at the exit IR; the arm pushes the PCB backwards.
        const base = { ...pose, x: lerp(exitTrip, exitStop, clamp01(t / 0.1)) };
        if (t < 0.28) return base;
        if (t < 0.58) {
          const f = ease((t - 0.28) / 0.3);
          return { ...base, z: lerp(0, -0.6, f), yaw: lerp(0, 0.25, f) };
        }
        const f = ease(clamp01((t - 0.58) / 0.2));
        return { ...base, z: lerp(-0.6, L.failTray[2], f), y: lerp(y, FAIL_FLOOR + 0.02, f), yaw: 0.25, tilt: Math.sin(f * Math.PI) * 0.3 };
      } else {
        const leave = L.beltHalf + length / 2 - 0.05;
        if (t < 0.55) return { ...pose, x: lerp(exitTrip, leave, t / 0.55) };
        const f = ease((t - 0.55) / 0.45);
        return { ...pose, x: lerp(leave, L.passTray[0], f), y: lerp(y, PASS_FLOOR + 0.02, f) + Math.sin(f * Math.PI) * 0.05, tilt: Math.sin(f * Math.PI) * -0.4 };
      }
  }
}

/**
 * Reject arm rotation from neutral (lying along the front rail): it only
 * moves while sorting a FAIL, after the conveyor has stopped, sweeping
 * across the belt (-pi/2) and back.
 */
export function armAngle(state: PoseState, elapsed: number) {
  if (state.phase !== "sorting" || state.decision !== "FAIL") return 0;
  const t = state.phaseDuration > 0 ? clamp01(elapsed / state.phaseDuration) : 1;
  const swing = -Math.PI / 2;
  if (t < 0.15) return 0;
  if (t < 0.55) return swing * ease((t - 0.15) / 0.4);
  if (t < 0.72) return swing;
  return swing * (1 - ease(clamp01((t - 0.72) / 0.28)));
}

/** The conveyor motor runs only while the PCB is meant to move on the belt. */
export function beltMoving(state: PoseState) {
  return state.phase === "feeding" || state.phase === "transporting" ||
    (state.phase === "sorting" && state.decision === "PASS");
}

function useImageTexture(url: string | null) {
  const [texture, setTexture] = useState<Texture | null>(null);
  useEffect(() => {
    if (!url) return;
    let disposed = false;
    let loaded: Texture | null = null;
    new TextureLoader().load(url, (value) => {
      if (disposed) { value.dispose(); return; }
      value.colorSpace = SRGBColorSpace;
      const image = value.image as { width?: number; height?: number } | undefined;
      if (image?.width && image.height && image.height > image.width) {
        value.center.set(0.5, 0.5);
        value.rotation = Math.PI / 2;
      }
      loaded = value;
      setTexture(value);
    }, undefined, () => { /* a plain board is drawn instead */ });
    return () => {
      disposed = true;
      loaded?.dispose();
      setTexture(null);
    };
  }, [url]);
  return url ? texture : null;
}

function Pcb({ state, length, across }: { state: SimulationState; length: number; across: number }) {
  const group = useRef<Group>(null);
  const texture = useImageTexture(state.imageUrl);
  useFrame(() => {
    const node = group.current;
    if (!node) return;
    const pose = boardPose(state, performance.now() - state.phaseStartedAt, length);
    node.visible = pose.visible;
    node.position.set(pose.x, pose.y, pose.z);
    node.rotation.set(0, pose.yaw, pose.tilt);
  });
  return (
    <group ref={group} visible={false}>
      <Box position={[0, 0, 0]} size={[length, PCB_THICKNESS, across]} color={COLORS.fr4} />
      {texture ? (
        <mesh position={[0, PCB_THICKNESS / 2 + 0.001, 0]} rotation={[-Math.PI / 2, 0, 0]}>
          <planeGeometry args={[length * 0.98, across * 0.98]} />
          <meshStandardMaterial map={texture} roughness={0.8} />
        </mesh>
      ) : (
        <>
          <Box position={[-length * 0.2, 0.014, 0]} size={[0.12, 0.012, 0.1]} color="#111827" />
          <Box position={[length * 0.22, 0.012, across * 0.2]} size={[0.06, 0.008, 0.04]} color={COLORS.pad} />
          <Box position={[length * 0.22, 0.012, -across * 0.2]} size={[0.06, 0.008, 0.04]} color={COLORS.pad} />
        </>
      )}
    </group>
  );
}

/** Belt, cleats and end rollers; they move only while the motor runs. */
function Conveyor({ moving }: { moving: boolean }) {
  const cleats = useRef<Group>(null);
  const rollers = useRef<Group>(null);
  const offset = useRef(0);
  const count = 20;
  useFrame((_, delta) => {
    if (!moving) return;
    const step = Math.min(delta, 0.05);
    offset.current = (offset.current + step * 0.9) % 0.2;
    cleats.current?.children.forEach((child, index) => {
      child.position.x = -L.beltHalf + ((index * 0.2 + offset.current) % (L.beltHalf * 2));
    });
    rollers.current?.children.forEach((child) => { child.rotation.y -= step * 18; });
  });
  return (
    <>
      <Box position={[0, -0.012, 0]} size={[L.beltHalf * 2, 0.024, L.beltWidth]} color={COLORS.belt} />
      <Box position={[0, -0.1, 0]} size={[L.beltHalf * 2, 0.012, L.beltWidth]} color={COLORS.belt} />
      <group ref={cleats}>
        {Array.from({ length: count }, (_, index) => (
          <Box key={index} position={[-L.beltHalf + index * 0.2, 0.001, 0]} size={[0.018, 0.004, L.beltWidth - 0.02]} color={COLORS.cleat} />
        ))}
      </group>
      <group ref={rollers}>
        {[-L.beltHalf, L.beltHalf].map((x) => (
          <group key={x} position={[x, -0.055, 0]} rotation={[Math.PI / 2, 0, 0]}>
            <Cylinder position={[0, 0, 0]} radius={0.05} length={L.beltWidth + 0.06} color={COLORS.aluminium} metal />
            <Box position={[0, 0, 0.052]} size={[0.012, L.beltWidth, 0.004]} color={COLORS.darkMetal} />
          </group>
        ))}
      </group>
      {/* Side rails and supports down to the base plate */}
      <Box position={[0, -0.03, 0.3]} size={[L.beltHalf * 2 + 0.16, 0.1, 0.04]} color={COLORS.aluminium} metal />
      {/* Rear rail, open in front of the FAIL tray so a rejected PCB can be pushed off */}
      {[[-2.08, REAR_GAP[0]], [REAR_GAP[1], 2.08]].map(([a, b]) => (
        <Box key={a} position={[(a + b) / 2, -0.03, -0.3]} size={[b - a, 0.1, 0.04]} color={COLORS.aluminium} metal />
      ))}
      {[-1.85, 1.85].flatMap((x) => [-0.3, 0.3].map((z) => (
        <Box key={`${x}${z}`} position={[x, (L.baseY - 0.08) / 2, z]} size={[0.07, -L.baseY - 0.08, 0.05]} color={COLORS.aluminium} metal />
      )))}
    </>
  );
}

function BasePlate() {
  return (
    <>
      <Box position={[0.35, L.baseY - 0.025, -0.12]} size={[5.9, 0.05, 2.3]} color={COLORS.base} metal />
      <mesh position={[0.35, L.baseY - 0.06, -0.12]} rotation={[-Math.PI / 2, 0, 0]}>
        <planeGeometry args={[12, 8]} />
        <meshStandardMaterial color="#0d1622" roughness={1} />
      </mesh>
    </>
  );
}

/** 12 V DC conveyor motor at the infeed roller and its motor driver (controlled by the ESP32). */
function DriveMotor({ running }: { running: boolean }) {
  const shaft = useRef<Group>(null);
  useFrame((_, delta) => { if (running && shaft.current) shaft.current.rotation.y -= Math.min(delta, 0.05) * 18; });
  const x = -L.beltHalf;
  return (
    <>
      <group position={[x, -0.055, 0.44]} rotation={[Math.PI / 2, 0, 0]}>
        <Cylinder position={[0, 0, 0]} radius={0.075} length={0.22} color="#9ca3af" metal />
        <Cylinder position={[0, -0.13, 0]} radius={0.06} length={0.04} color={COLORS.darkMetal} metal />
        <group ref={shaft} position={[0, 0.15, 0]}>
          <Cylinder position={[0, 0, 0]} radius={0.04} length={0.08} color="#d1d5db" metal />
          <Box position={[0, 0, 0.041]} size={[0.01, 0.07, 0.004]} color={COLORS.darkMetal} />
        </group>
      </group>
      <Box position={[x, (L.baseY - 0.13) / 2, 0.44]} size={[0.12, -L.baseY - 0.13, 0.04]} color={COLORS.aluminium} metal />
      {/* Motor driver module on the base plate */}
      <Box position={[-1.45, L.baseY + 0.012, 0.75]} size={[0.43, 0.025, 0.43]} color="#b91c1c" />
      <Box position={[-1.45, L.baseY + 0.07, 0.72]} size={[0.23, 0.09, 0.16]} color="#111827" metal />
      {[-0.08, -0.04, 0, 0.04, 0.08].map((dx) => (
        <Box key={dx} position={[-1.45 + dx, L.baseY + 0.13, 0.72]} size={[0.012, 0.05, 0.16]} color="#111827" metal />
      ))}
      <Wire from={[-1.6, L.baseY + 0.03, 0.6]} to={[x + 0.02, -0.12, 0.5]} />
      <Wire from={[-1.56, L.baseY + 0.03, 0.6]} to={[x + 0.05, -0.12, 0.48]} color={COLORS.wire2} />
    </>
  );
}

/** Top frame with the stationary ESP32-CAM facing down (no flash LED). */
function CameraFrame({ capturing }: { capturing: boolean }) {
  const cone = useRef<MeshStandardMaterial>(null);
  useFrame(({ clock }) => {
    if (cone.current) cone.current.opacity = capturing ? 0.12 + 0.08 * Math.sin(clock.elapsedTime * 25) : 0.05;
  });
  const z = -0.62;
  const top = 1.42;
  const posts = [L.cameraX - 0.75, L.cameraX + 0.75];
  return (
    <>
      {posts.map((x) => (
        <group key={x}>
          <Box position={[x, (top + L.baseY) / 2, z]} size={[0.1, top - L.baseY, 0.1]} color={COLORS.aluminium} metal />
          <Box position={[x, L.baseY + 0.02, z]} size={[0.22, 0.03, 0.22]} color={COLORS.aluminium} metal />
        </group>
      ))}
      {[top - 0.04, top - 0.16].map((y) => (
        <Cylinder key={y} position={[L.cameraX, y, z]} radius={0.025} length={1.5} rotation={[0, 0, Math.PI / 2]} color="#d1d5db" metal />
      ))}
      {/* Fixed bracket out over the belt */}
      <Box position={[L.cameraX, top - 0.1, z / 2]} size={[0.12, 0.08, -z + 0.12]} color={COLORS.aluminium} metal />
      <Box position={[L.cameraX, L.cameraY + 0.12, 0]} size={[0.05, 0.12, 0.05]} color={COLORS.darkMetal} metal />
      {/* ESP32-CAM: board, shielded module and OV2640 lens, facing down */}
      <Box position={[L.cameraX, L.cameraY + 0.055, 0]} size={[0.3, 0.012, 0.44]} color="#111827" />
      <Box position={[L.cameraX, L.cameraY + 0.068, -0.06]} size={[0.18, 0.016, 0.26]} color="#cbd5e1" metal />
      <Box position={[L.cameraX, L.cameraY + 0.04, 0.09]} size={[0.09, 0.02, 0.09]} color="#1f2937" />
      <Cylinder position={[L.cameraX, L.cameraY + 0.015, 0.09]} radius={0.035} length={0.04} color="#0b0f17" metal />
      <Wire from={[L.cameraX + 0.12, L.cameraY + 0.06, -0.2]} to={[posts[1], top - 0.25, z + 0.06]} color="#334155" />
      <Wire from={[posts[1] + 0.06, top - 0.25, z + 0.06]} to={[posts[1] + 0.06, L.baseY + 0.05, z + 0.06]} color="#334155" />
      {/* Field of view: covers the supported boards with margin. */}
      <group position={[L.cameraX, L.cameraY / 2, 0.09]} scale={[1, 1, 0.62]}>
        <mesh rotation={[0, Math.PI / 4, 0]}>
          <coneGeometry args={[L.fovHalf * Math.SQRT2, L.cameraY, 4, 1, true]} />
          <meshBasicMaterial ref={cone} color="#7dd3fc" transparent opacity={0.05} depthWrite={false} side={DoubleSide} />
        </mesh>
      </group>
    </>
  );
}

/** A reflective IR module on one rail; its LED lights while the PCB is in front of it. */
function IRSensor({ x: beamX, side, activeColor, isBlocked }: { x: number; side: 1 | -1; activeColor: string; isBlocked: () => boolean }) {
  const led = useRef<MeshStandardMaterial>(null);
  const beam = useRef<Mesh>(null);
  useFrame(() => {
    const blocked = isBlocked();
    if (led.current) {
      led.current.color = new Color(blocked ? activeColor : COLORS.irOff);
      led.current.emissive = new Color(blocked ? activeColor : "#000000");
    }
    if (beam.current) beam.current.visible = !blocked;
  });
  const z = side * 0.36;
  const x = beamX + 0.06; // the module sits just past its beam
  return (
    <>
      <Box position={[x, -0.03, z + side * 0.03]} size={[0.06, 0.12, 0.03]} color={COLORS.aluminium} metal />
      <Box position={[x, 0.04, z]} size={[0.1, 0.06, 0.02]} color="#1d4ed8" />
      {[-0.04, 0.0].map((dx, index) => (
        <Cylinder key={dx} position={[x + dx, 0.04, z - side * 0.02]} radius={0.012} length={0.03} rotation={[Math.PI / 2, 0, 0]} color={index ? "#111827" : "#e5e7eb"} />
      ))}
      <mesh position={[x + 0.03, 0.08, z]}>
        <boxGeometry args={[0.02, 0.015, 0.015]} />
        <meshStandardMaterial ref={led} color={COLORS.irOff} emissiveIntensity={2} />
      </mesh>
      <mesh ref={beam} position={[beamX, 0.01, z / 2]}>
        <boxGeometry args={[0.004, 0.004, 0.34]} />
        <meshBasicMaterial color="#ef4444" transparent opacity={0.45} />
      </mesh>
    </>
  );
}

/** MG996R servo at the front, reject arm lying along the front rail at rest. */
function ServoRejectArm({ state }: { state: SimulationState }) {
  const arm = useRef<Group>(null);
  useFrame(() => {
    if (arm.current) arm.current.rotation.y = Math.PI + armAngle(state, performance.now() - state.phaseStartedAt);
  });
  const { servoX: x, servoZ: z } = L;
  return (
    <>
      <Box position={[x + 0.1, -0.2, z + 0.06]} size={[0.4, 0.38, 0.2]} color={COLORS.servo} />
      <Box position={[x + 0.1, -0.07, z + 0.06]} size={[0.54, 0.025, 0.2]} color={COLORS.servo} />
      <Box position={[x + 0.1, (L.baseY - 0.39) / 2, z + 0.06]} size={[0.3, -L.baseY - 0.39, 0.16]} color={COLORS.aluminium} metal />
      <Cylinder position={[x, 0.0, z]} radius={0.012} length={0.06} color="#d1d5db" metal />
      <group ref={arm} position={[x, 0.045, z]} rotation={[0, Math.PI, 0]}>
        <Cylinder position={[0, -0.02, 0]} radius={0.05} length={0.02} color="#f8fafc" />
        <Box position={[L.armLength / 2, 0, 0]} size={[L.armLength, 0.06, 0.025]} color={COLORS.arm} metal />
        <Box position={[L.armLength / 2, 0, -0.02]} size={[L.armLength - 0.05, 0.05, 0.012]} color="#f97316" />
      </group>
      <Wire from={[x + 0.3, -0.25, z + 0.1]} to={[-1.25, L.baseY + 0.03, 0.75]} />
    </>
  );
}

function Tray({ position, color, count, floor, stand = false }: { position: Vec3; color: string; count: number; floor: number; stand?: boolean }) {
  const [x, y, z] = position;
  const w = 0.92, d = 0.6, h = 0.14;
  return (
    <group>
      <Box position={[x, y - h / 2, z]} size={[w, 0.02, d]} color={color} />
      <Box position={[x - w / 2, y, z]} size={[0.02, h, d]} color={color} />
      <Box position={[x + w / 2, y, z]} size={[0.02, h, d]} color={color} />
      <Box position={[x, y, z - d / 2]} size={[w, h, 0.02]} color={color} />
      <Box position={[x, y, z + d / 2]} size={[w, h, 0.02]} color={color} />
      {stand && <Box position={[x, (y - h / 2 + L.baseY) / 2, z]} size={[0.5, y - h / 2 - L.baseY, 0.3]} color={COLORS.aluminium} metal />}
      {Array.from({ length: Math.min(count, 8) }, (_, index) => (
        <Box key={index} position={[x + ((index % 2) - 0.5) * 0.06, floor + 0.01 + index * 0.018, z + ((index % 3) - 1) * 0.03]}
          size={[0.5, PCB_THICKNESS, 0.36]} color={COLORS.fr4} rotation={[0, (index % 3 - 1) * 0.15, 0]} />
      ))}
    </group>
  );
}

function Scene({ state, length, across }: { state: SimulationState; length: number; across: number }) {
  const blockedAt = (sensorX: number) => () => {
    const pose = boardPose(state, performance.now() - state.phaseStartedAt, length);
    return pose.visible && Math.abs(pose.z) < L.beltWidth / 2 && pose.y < 0.05 && Math.abs(pose.x - sensorX) <= length / 2;
  };
  const moving = beltMoving(state);
  return (
    <>
      <color attach="background" args={["#0f1a28"]} />
      <hemisphereLight args={["#e2e8f0", "#0b1220", 1.2]} />
      <directionalLight position={[2, 6, 5]} intensity={1.8} />
      <directionalLight position={[-4, 3, -4]} intensity={0.45} />
      <BasePlate />
      <Conveyor moving={moving} />
      <DriveMotor running={moving} />
      <CameraFrame capturing={state.phase === "capturing"} />
      {/* Positioning IR at the front, exit IR at the back, opposite the reject arm */}
      <IRSensor x={L.positionIrX} side={1} activeColor={COLORS.irPosition} isBlocked={blockedAt(L.positionIrX)} />
      <IRSensor x={L.exitIrX} side={-1} activeColor={COLORS.irExit} isBlocked={blockedAt(L.exitIrX)} />
      <ServoRejectArm state={state} />
      <Tray position={L.passTray} color={COLORS.passTray} count={state.pass} floor={PASS_FLOOR} />
      <Tray position={L.failTray} color={COLORS.failTray} count={state.fail} floor={FAIL_FLOOR} stand />
      <Pcb state={state} length={length} across={across} />
    </>
  );
}

export default function MachineScene({ state, widthMm, heightMm }: { state: SimulationState; widthMm?: number | null; heightMm?: number | null }) {
  const { length, across } = useMemo(() => boardSize(widthMm, heightMm), [widthMm, heightMm]);
  const animating = state.phase !== "idle" && state.phase !== "attention";
  return (
    <Canvas
      frameloop={animating ? "always" : "demand"}
      dpr={[1, 1.5]}
      camera={{ position: [0.5, 2.5, 4.6], fov: 40 }}
      onCreated={({ camera }) => camera.lookAt(0.3, -0.05, -0.15)}
      fallback={<p className="p-6 text-sm text-muted-foreground">3D graphics are unavailable on this device.</p>}
    >
      <Scene state={state} length={length} across={across} />
    </Canvas>
  );
}
