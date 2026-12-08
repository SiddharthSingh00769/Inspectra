"use client";

import { useEffect, useRef } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import {
  CSS2DObject,
  CSS2DRenderer,
} from "three/examples/jsm/renderers/CSS2DRenderer.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

import {
  type SimBoard,
  type SimLayout,
  type SimSnapshot,
} from "@/lib/simulator";

/*
 * 3D model of the MVP prototype, driven by the live simulator.
 *
 * Machine (as built): aluminium base plate; a light conveyor belt driven
 * by a 12 V DC motor; an IR presence sensor at the belt edge; a gantry of
 * two aluminium uprights behind the belt joined by twin steel rods, on
 * which a NEMA17 stepper (A4988 driver) moves the camera carriage along X
 * with a drag chain; a Raspberry Pi Camera v1.3 under the carriage; a
 * Raspberry Pi 4 doing image processing and machine control. After the
 * gantry, a small servo pusher sorts rejects into the FAIL tray; passed
 * boards run off the belt end into the PASS bin.
 *
 * Units are millimetres. three.js x = belt x (shifted to centre the
 * scene), y up, z across the belt (board image top row at -z, the gantry
 * side). Boards and the camera ease towards each ~16 Hz snapshot.
 */

export type ScenePreset = "overview" | "station" | "sorter";

const BELT_W = 70;
const BELT_START = -80;
const BOARD_T = 1.6;
const BASE_Y = -34; // top of the base plate
const ROLLER_R = 9;
const GANTRY_Z = -(BELT_W / 2 + 24); // uprights and rods, behind the belt
const ROD_Y = 150; // upper rod
const ROD_GAP = 24; // upper to lower rod
const CARRIAGE_Y = ROD_Y - ROD_GAP / 2;
const STACK_STEP = 2.2;
const STACK_LIMIT = 10;

const COLORS = {
  idle: 0x475569,
  scanning: 0x2563eb,
  // Identification sweep, and boards held because they were not identified.
  overview: 0x8b5cf6,
  PASS: 0x16a34a,
  FAIL: 0xdc2626,
  REVIEW: 0xd97706,
};

interface BoardView {
  group: THREE.Group;
  edges: THREE.LineSegments;
  glow: THREE.Mesh;
  label: CSS2DObject;
  labelEl: HTMLDivElement;
  seen: number;
}

/** Callout in the style of the prototype drawing. */
function calloutElement(title: string, subtitle?: string) {
  const el = document.createElement("div");
  el.style.cssText = [
    "background:#fef9c3",
    "border:1.5px solid #1e3a8a",
    "color:#1e3a8a",
    "font-family:'Segoe Print','Comic Sans MS','Bradley Hand',cursive",
    "font-size:11px",
    "line-height:1.25",
    "text-align:center",
    "padding:4px 9px",
    "border-radius:9px",
    "white-space:nowrap",
    "box-shadow:0 2px 6px rgba(30,58,138,0.18)",
    "pointer-events:none",
    "user-select:none",
  ].join(";");
  const strong = document.createElement("div");
  strong.textContent = title;
  strong.style.fontWeight = "700";
  el.appendChild(strong);
  if (subtitle) {
    const small = document.createElement("div");
    small.textContent = subtitle;
    small.style.fontSize = "10px";
    el.appendChild(small);
  }
  return el;
}

function boardLabelElement() {
  const el = document.createElement("div");
  el.style.cssText = [
    "background:rgba(15,23,42,0.85)",
    "color:#f8fafc",
    "font:600 11px/1.2 ui-sans-serif,system-ui,sans-serif",
    "padding:3px 8px",
    "border-radius:6px",
    "white-space:nowrap",
    "box-shadow:0 2px 8px rgba(0,0,0,0.25)",
    "pointer-events:none",
    "user-select:none",
  ].join(";");
  return el;
}

function ease(current: number, target: number, rate: number, dt: number) {
  return current + (target - current) * (1 - Math.exp(-rate * dt));
}

function beltTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = 64;
  canvas.height = 64;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#d9dde3";
  ctx.fillRect(0, 0, 64, 64);
  ctx.fillStyle = "#c5cad2";
  ctx.fillRect(0, 0, 3, 64);
  for (let i = 0; i < 90; i += 1) {
    ctx.fillStyle = `rgba(120,130,145,${((i * 7) % 10) / 120})`;
    ctx.fillRect((i * 29) % 64, (i * 17) % 64, 2, 2);
  }
  const texture = new THREE.CanvasTexture(canvas);
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

/** Aluminium extrusion look: light with a dark slot down the middle. */
function extrusionTexture() {
  const canvas = document.createElement("canvas");
  canvas.width = 32;
  canvas.height = 32;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "#e5e7eb";
  ctx.fillRect(0, 0, 32, 32);
  ctx.fillStyle = "#9ca3af";
  ctx.fillRect(14, 0, 4, 32);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

/** Unit pyramid: apex at the origin, base 1 x 1 at y = -1. */
function pyramidGeometry() {
  const apex = [0, 0, 0];
  const a = [-0.5, -1, -0.5];
  const b = [0.5, -1, -0.5];
  const c = [0.5, -1, 0.5];
  const d = [-0.5, -1, 0.5];
  const positions = [
    ...apex, ...a, ...b,
    ...apex, ...b, ...c,
    ...apex, ...c, ...d,
    ...apex, ...d, ...a,
  ];
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.computeVertexNormals();
  return geometry;
}

export function FactoryScene({
  layout,
  liveRef,
  preset,
  presetNonce,
  showLabels,
  simUrl,
}: {
  simUrl: string;
  layout: SimLayout;
  liveRef: React.RefObject<{ snapshot: SimSnapshot | null; at: number }>;
  preset: ScenePreset;
  presetNonce: number;
  showLabels: boolean;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const presetRef = useRef<{ preset: ScenePreset; nonce: number }>({
    preset,
    nonce: presetNonce,
  });
  const labelsRef = useRef(showLabels);

  useEffect(() => {
    presetRef.current = { preset, nonce: presetNonce };
  }, [preset, presetNonce]);

  useEffect(() => {
    labelsRef.current = showLabels;
  }, [showLabels]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    // ---------- layout (belt mm) ----------
    const stationStart = layout.stop_mm - 72;
    const stationEnd = layout.stop_mm + 6;
    const uprightL = stationStart - 50;
    const uprightR = stationEnd + 44;
    const homeX = stationStart + 12;
    const sorterX = layout.sort_mm - 27;
    const beltEnd = layout.sort_mm + 45;
    const binX = beltEnd + 48;
    const plateStart = BELT_START - 70;
    const plateEnd = binX + 130;
    const centre = (plateStart + plateEnd) / 2;
    const X = (beltMm: number) => beltMm - centre;

    // ---------- renderer, scene, camera ----------
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.0;
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    container.appendChild(renderer.domElement);
    renderer.domElement.style.display = "block";

    const labels = new CSS2DRenderer();
    labels.domElement.style.position = "absolute";
    labels.domElement.style.inset = "0";
    labels.domElement.style.pointerEvents = "none";
    container.appendChild(labels.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x161c28);
    scene.fog = new THREE.Fog(0x161c28, 1000, 2200);

    const pmrem = new THREE.PMREMGenerator(renderer);
    const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = environment;

    const camera = new THREE.PerspectiveCamera(36, 1, 5, 6000);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.maxPolarAngle = 1.48;
    controls.minDistance = 90;
    controls.maxDistance = 1600;

    // ---------- lights ----------
    scene.add(new THREE.HemisphereLight(0xffffff, 0x334155, 1.0));
    const sun = new THREE.DirectionalLight(0xffffff, 2.0);
    sun.position.set(-260, 520, 420);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -420;
    sun.shadow.camera.right = 420;
    sun.shadow.camera.top = 260;
    sun.shadow.camera.bottom = -260;
    sun.shadow.camera.near = 50;
    sun.shadow.camera.far = 1500;
    sun.shadow.bias = -0.0004;
    scene.add(sun);

    const disposables: { dispose: () => void }[] = [environment, pmrem];
    const track = <T extends { dispose: () => void }>(item: T) => {
      disposables.push(item);
      return item;
    };

    const standard = (params: THREE.MeshStandardMaterialParameters) =>
      track(new THREE.MeshStandardMaterial(params));

    const aluminium = standard({ color: 0xdfe3e8, metalness: 0.55, roughness: 0.38 });
    const extrusion = standard({ map: track(extrusionTexture()), metalness: 0.4, roughness: 0.45 });
    const steel = standard({ color: 0xc7ccd3, metalness: 0.95, roughness: 0.18 });
    const darkGrey = standard({ color: 0x3f444c, metalness: 0.4, roughness: 0.5 });
    const black = standard({ color: 0x1f2328, metalness: 0.2, roughness: 0.6 });
    const piGreen = standard({ color: 0x22c55e, metalness: 0.1, roughness: 0.5 });
    const driverRed = standard({ color: 0xdc2626, metalness: 0.1, roughness: 0.55 });
    const servoBlue = standard({ color: 0x2563eb, metalness: 0.1, roughness: 0.5 });
    const white = standard({ color: 0xf8fafc, metalness: 0.1, roughness: 0.6 });
    const glassMat = standard({ color: 0x0f172a, metalness: 0.9, roughness: 0.05 });

    const box = (w: number, h: number, d: number, material: THREE.Material) => {
      const mesh = new THREE.Mesh(track(new THREE.BoxGeometry(w, h, d)), material);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      return mesh;
    };
    const cylinder = (
      rTop: number, rBottom: number, height: number, material: THREE.Material, segments = 24
    ) => {
      const mesh = new THREE.Mesh(
        track(new THREE.CylinderGeometry(rTop, rBottom, height, segments)),
        material
      );
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      return mesh;
    };
    const place = <T extends THREE.Object3D>(object: T, x: number, y: number, z: number) => {
      object.position.set(x, y, z);
      scene.add(object);
      return object;
    };

    const callouts: CSS2DObject[] = [];
    const callout = (title: string, subtitle: string | undefined, x: number, y: number, z: number) => {
      const label = new CSS2DObject(calloutElement(title, subtitle));
      label.position.set(x, y, z);
      scene.add(label);
      callouts.push(label);
      return label;
    };

    // ---------- table and base plate ----------
    const table = new THREE.Mesh(
      track(new THREE.PlaneGeometry(5000, 5000)),
      standard({ color: 0x252d3c, roughness: 0.9 })
    );
    table.rotation.x = -Math.PI / 2;
    table.position.y = BASE_Y - 8;
    table.receiveShadow = true;
    scene.add(table);

    const plateBack = BELT_W / 2 + 75;
    const plateFront = BELT_W / 2 + 95;
    place(
      box(plateEnd - plateStart, 8, plateBack + plateFront, aluminium),
      X(centre), BASE_Y - 4, (plateFront - plateBack) / 2
    );
    for (const px of [plateStart + 12, plateEnd - 12]) {
      for (const pz of [-plateBack + 12, plateFront - 12]) {
        place(cylinder(3, 3, 1.5, steel, 16), X(px), BASE_Y + 0.6, pz);
      }
    }

    // ---------- conveyor ----------
    const beltLength = beltEnd - BELT_START;
    const beltMid = (BELT_START + beltEnd) / 2;
    const beltMap = track(beltTexture());
    beltMap.repeat.set(beltLength / 10, 1);
    const beltMaterial = standard({ map: beltMap, roughness: 0.85, metalness: 0.02 });
    place(box(beltLength, 1.5, BELT_W, beltMaterial), X(beltMid), -0.75, 0);
    place(box(beltLength, 1.5, BELT_W, beltMaterial), X(beltMid), -2 * ROLLER_R + 0.75, 0);

    const rollers: THREE.Mesh[] = [];
    const endBlockHeight = -ROLLER_R - BASE_Y + 6;
    for (const end of [BELT_START, beltEnd]) {
      const roller = cylinder(ROLLER_R, ROLLER_R, BELT_W + 2, beltMaterial, 32);
      roller.rotation.x = Math.PI / 2;
      place(roller, X(end), -ROLLER_R, 0);
      rollers.push(roller);
      const axle = cylinder(2.5, 2.5, BELT_W + 22, steel, 12);
      axle.rotation.x = Math.PI / 2;
      place(axle, X(end), -ROLLER_R, 0);
      for (const side of [-1, 1]) {
        // End blocks holding the rollers, as on the prototype.
        place(
          box(26, endBlockHeight, 12, aluminium),
          X(end), BASE_Y + endBlockHeight / 2, side * (BELT_W / 2 + 9)
        );
      }
    }
    for (const side of [-1, 1]) {
      place(box(beltLength - 20, 10, 4, aluminium), X(beltMid), -ROLLER_R - 1, side * (BELT_W / 2 + 4));
    }

    // 12 V DC conveyor motor on the near side of the drive roller
    const motorZ = BELT_W / 2 + 36;
    const motor = cylinder(14, 14, 40, steel, 32);
    motor.rotation.x = Math.PI / 2;
    place(motor, X(BELT_START), -ROLLER_R, motorZ);
    const motorCap = cylinder(15, 15, 4, darkGrey, 32);
    motorCap.rotation.x = Math.PI / 2;
    place(motorCap, X(BELT_START), -ROLLER_R, motorZ + 21);
    const mountHeight = -ROLLER_R - 12 - BASE_Y;
    place(box(30, mountHeight, 26, darkGrey), X(BELT_START), BASE_Y + mountHeight / 2, motorZ);
    callout("Conveyor Motor", "(12 V DC)", X(BELT_START - 40), 14, motorZ + 40);
    callout("Conveyor Belt", undefined, X(BELT_START + 60), 22, -BELT_W / 2 - 10);

    // ---------- IR presence sensor ----------
    const irZ = BELT_W / 2 + 13;
    place(box(10, -6 - BASE_Y, 10, darkGrey), X(layout.ir_mm), BASE_Y + (-6 - BASE_Y) / 2, irZ);
    place(box(14, 16, 14, darkGrey), X(layout.ir_mm), 2, irZ);
    const irLedMat = standard({ color: 0x7f1d1d, emissive: 0xef4444, emissiveIntensity: 0.25 });
    const irLed = new THREE.Mesh(track(new THREE.SphereGeometry(2.6, 16, 12)), irLedMat);
    place(irLed, X(layout.ir_mm), 6, irZ - 7.2);
    const irBeamMat = track(new THREE.MeshBasicMaterial({ color: 0xef4444, transparent: true, opacity: 0 }));
    const irBeam = cylinder(0.6, 0.6, BELT_W + 6, irBeamMat, 8);
    irBeam.castShadow = false;
    irBeam.rotation.x = Math.PI / 2;
    place(irBeam, X(layout.ir_mm), 6, 0);
    callout("PCB Presence /", "Position Sensor (IR)", X(layout.ir_mm), -6, irZ + 50);

    // ---------- inspection area ----------
    const areaLength = stationEnd - stationStart;
    const area = new THREE.Mesh(
      track(new THREE.PlaneGeometry(areaLength, BELT_W - 8)),
      track(new THREE.MeshBasicMaterial({ color: 0x2563eb, transparent: true, opacity: 0.08, depthWrite: false }))
    );
    area.rotation.x = -Math.PI / 2;
    place(area, X((stationStart + stationEnd) / 2), 0.04, 0);
    const areaEdges = new THREE.LineSegments(
      track(new THREE.EdgesGeometry(area.geometry)),
      track(new THREE.LineDashedMaterial({ color: 0x2563eb, dashSize: 4, gapSize: 3 }))
    );
    areaEdges.rotation.copy(area.rotation);
    areaEdges.computeLineDistances();
    place(areaEdges, X((stationStart + stationEnd) / 2), 0.05, 0);

    // ---------- gantry: uprights, rods, stepper ----------
    const uprightH = ROD_Y + 18 - BASE_Y;
    for (const ux of [uprightL, uprightR]) {
      place(box(22, uprightH, 22, extrusion), X(ux), BASE_Y + uprightH / 2, GANTRY_Z);
      place(box(24, 4, 24, darkGrey), X(ux), ROD_Y + 20, GANTRY_Z);
      place(box(26, ROD_GAP + 18, 20, aluminium), X(ux), CARRIAGE_Y, GANTRY_Z + 10);
      place(box(40, 6, 40, aluminium), X(ux), BASE_Y + 3, GANTRY_Z);
    }
    place(
      box(uprightR - uprightL, 18, 18, extrusion),
      X((uprightL + uprightR) / 2), BASE_Y + 22, GANTRY_Z
    );

    const rodZ = GANTRY_Z + 12;
    for (const ry of [ROD_Y, ROD_Y - ROD_GAP]) {
      const rod = cylinder(4, 4, uprightR - uprightL, steel, 20);
      rod.rotation.z = Math.PI / 2;
      place(rod, X((uprightL + uprightR) / 2), ry, rodZ);
    }

    // NEMA17 stepper on the left upright
    const nemaX = uprightL - 13 - 22;
    place(box(40, 42, 42, black), X(nemaX), CARRIAGE_Y, rodZ);
    for (const dx of [-21, 21]) {
      place(box(4, 43, 43, steel), X(nemaX + dx), CARRIAGE_Y, rodZ);
    }
    const shaft = cylinder(2.5, 2.5, 14, steel, 12);
    shaft.rotation.z = Math.PI / 2;
    place(shaft, X(uprightL - 10), CARRIAGE_Y, rodZ);
    callout("NEMA17", "Stepper Motor (X-axis)", X(nemaX - 36), CARRIAGE_Y + 56, GANTRY_Z);
    callout("X-axis Movement", "←  →", X((uprightL + uprightR) / 2 + 30), ROD_Y + 48, GANTRY_Z);

    // ---------- camera carriage with the Pi camera ----------
    const carriage = new THREE.Group();
    carriage.add(box(36, ROD_GAP + 22, 28, aluminium));
    for (const ry of [ROD_GAP / 2, -ROD_GAP / 2]) {
      for (const sx of [-19.5, 19.5]) {
        const bush = cylinder(6, 6, 3, darkGrey, 16);
        bush.rotation.z = Math.PI / 2;
        bush.position.set(sx, ry, 0);
        carriage.add(bush);
      }
    }
    // Arm reaching forward over the belt centre (local z = -rodZ there).
    const reach = -rodZ;
    const arm = box(16, 12, reach + 8, aluminium);
    arm.position.set(0, -ROD_GAP / 2 - 14, (reach + 8) / 2 - 4);
    const tube = cylinder(7, 7, 26, darkGrey, 24);
    tube.position.set(0, -ROD_GAP / 2 - 33, reach);
    const camModule = box(25, 2, 24, piGreen);
    camModule.position.set(0, -ROD_GAP / 2 - 47, reach);
    const lensBlock = box(9, 6, 9, black);
    lensBlock.position.set(0, -ROD_GAP / 2 - 51, reach);
    const lensGlass = new THREE.Mesh(track(new THREE.CircleGeometry(3.4, 24)), glassMat);
    lensGlass.rotation.x = Math.PI / 2;
    lensGlass.position.set(0, -ROD_GAP / 2 - 54.1, reach);
    carriage.add(arm, tube, camModule, lensBlock, lensGlass);
    place(carriage, X(homeX), CARRIAGE_Y, rodZ);
    const lensY = CARRIAGE_Y - ROD_GAP / 2 - 54;

    const cameraCallout = callout("Movable Camera", "(X-axis)", 0, 0, 0);
    const piCamCallout = callout("Raspberry Pi Camera", "(v1.3)", 0, 0, 0);

    // Drag chain: links along a loop from the left upright to the carriage.
    const chainLinks: THREE.Mesh[] = [];
    const linkGeometry = track(new THREE.BoxGeometry(6, 5, 12));
    for (let i = 0; i < 36; i += 1) {
      const link = new THREE.Mesh(linkGeometry, black);
      link.castShadow = true;
      scene.add(link);
      chainLinks.push(link);
    }
    const chainCurve = new THREE.CatmullRomCurve3(
      Array.from({ length: 5 }, () => new THREE.Vector3())
    );
    const xAxis = new THREE.Vector3(1, 0, 0);
    const updateChain = (camX: number) => {
      const fixedX = X(uprightL + 16);
      const topY = ROD_Y + 62;
      const midX = (X(camX) + fixedX) / 2;
      const p = chainCurve.points;
      p[0].set(X(camX), CARRIAGE_Y + ROD_GAP / 2 + 13, rodZ);
      p[1].set(X(camX) - 3, topY - 16, rodZ);
      p[2].set(midX, topY, rodZ);
      p[3].set(fixedX + 3, topY - 16, rodZ);
      p[4].set(fixedX, CARRIAGE_Y + ROD_GAP / 2 + 13, rodZ);
      chainLinks.forEach((link, i) => {
        const t = i / (chainLinks.length - 1);
        link.position.copy(chainCurve.getPointAt(t));
        link.quaternion.setFromUnitVectors(xAxis, chainCurve.getTangentAt(t).normalize());
      });
    };

    // Field of view, capture flash, captured-region tiles
    const fovMaterial = track(
      new THREE.MeshBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.08, side: THREE.DoubleSide, depthWrite: false })
    );
    const pyramid = track(pyramidGeometry());
    const frustum = new THREE.Mesh(pyramid, fovMaterial);
    const frustumEdges = new THREE.LineSegments(
      track(new THREE.EdgesGeometry(pyramid)),
      track(new THREE.LineBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.55 }))
    );
    const footprint = new THREE.Mesh(
      track(new THREE.PlaneGeometry(1, 1)),
      track(new THREE.MeshBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.2, depthWrite: false }))
    );
    footprint.rotation.x = -Math.PI / 2;
    scene.add(frustum, frustumEdges, footprint);

    const flash = new THREE.SpotLight(0xffffff, 0, 220, 0.6, 0.6, 1.2);
    scene.add(flash, flash.target);

    const tileMaterial = track(
      new THREE.MeshBasicMaterial({ color: 0x16a34a, transparent: true, opacity: 0.18, depthWrite: false })
    );
    const tileGeometry = track(new THREE.PlaneGeometry(1, 1));
    const tiles: THREE.Mesh[] = [];
    for (let i = 0; i < 16; i += 1) {
      const tile = new THREE.Mesh(tileGeometry, tileMaterial);
      tile.rotation.x = -Math.PI / 2;
      tile.visible = false;
      scene.add(tile);
      tiles.push(tile);
    }
    // Frames of the identification sweep (the machine does not know the
    // board's design yet), outlined in violet.
    const sweepMaterial = track(
      new THREE.MeshBasicMaterial({ color: 0x8b5cf6, transparent: true, opacity: 0.12, depthWrite: false })
    );
    const sweepTiles: THREE.Mesh[] = [];
    for (let i = 0; i < 32; i += 1) {
      const tile = new THREE.Mesh(tileGeometry, sweepMaterial);
      tile.rotation.x = -Math.PI / 2;
      tile.visible = false;
      scene.add(tile);
      sweepTiles.push(tile);
    }

    // ---------- servo sorter, FAIL tray, PASS bin ----------
    const servoZ = -(BELT_W / 2 + 16);
    place(box(24, 24, 14, servoBlue), X(sorterX), 4, servoZ);
    place(box(34, 3, 14, servoBlue), X(sorterX), 0, servoZ);
    const servoPost = -8 - BASE_Y;
    place(box(18, servoPost, 10, aluminium), X(sorterX), BASE_Y + servoPost / 2, servoZ);
    const pushRod = cylinder(1.6, 1.6, 1, steel, 12);
    pushRod.rotation.x = Math.PI / 2;
    scene.add(pushRod);
    const paddle = box(40, 10, 2.5, white);
    scene.add(paddle);
    callout("Servo Sorter", undefined, X(sorterX), 36, servoZ - 10);

    const trayZ = BELT_W / 2 + 50;
    const trayY = BASE_Y + 2;
    const trayMat = standard({ color: 0xfca5a5, metalness: 0.1, roughness: 0.6 });
    place(box(72, 2, 56, trayMat), X(sorterX), trayY - 1, trayZ);
    for (const [dx, dz, w, d] of [[0, -28, 72, 2], [0, 28, 72, 2], [-36, 0, 2, 56], [36, 0, 2, 56]]) {
      place(box(w, 12, d, trayMat), X(sorterX) + dx, trayY + 5, trayZ + dz);
    }
    callout("FAIL Tray", undefined, X(sorterX), trayY + 28, trayZ + 36);

    const binY = BASE_Y + 2;
    const binMat = standard({ color: 0x86efac, metalness: 0.1, roughness: 0.6 });
    place(box(80, 2, 74, binMat), X(binX), binY - 1, 0);
    for (const [dx, dz, w, d] of [[0, -37, 80, 2], [0, 37, 80, 2], [40, 0, 2, 74]]) {
      place(box(w, 14, d, binMat), X(binX) + dx, binY + 6, dz);
    }
    const chuteRun = binX - 40 - beltEnd;
    const chuteDrop = -binY - 6;
    const chute = box(Math.hypot(chuteRun, chuteDrop), 1.5, BELT_W - 4, aluminium);
    chute.rotation.z = -Math.atan2(chuteDrop, chuteRun);
    place(chute, X(beltEnd + ROLLER_R + chuteRun / 2), -chuteDrop / 2 - 4, 0);
    callout("PASS Bin", undefined, X(binX), binY + 32, 46);

    // ---------- Raspberry Pi 4 and A4988 driver ----------
    const piX = binX + 78;
    const piZ = -(BELT_W / 2 + 46);
    place(box(96, 70, 4, aluminium), X(piX), BASE_Y + 35, piZ - 4); // mounting plate
    const pi = new THREE.Group();
    pi.add(box(85, 56, 1.6, piGreen));
    const soc = box(15, 15, 2, steel);
    soc.position.set(-8, 4, 1.6);
    pi.add(soc);
    for (const [px, py, w, h, d] of [
      [36, 14, 17, 13, 14], [36, -4, 17, 13, 14], [34, -21, 21, 13, 16],
    ]) {
      const port = box(w, h, d, steel);
      port.position.set(px, py, d / 2);
      pi.add(port);
    }
    const header = box(50, 5, 8, black);
    header.position.set(-8, 24, 4);
    pi.add(header);
    place(pi, X(piX), BASE_Y + 38, piZ);
    callout("Raspberry Pi 4", "(Image Processing + Machine Control)", X(piX), BASE_Y + 100, piZ);

    const driverX = binX + 84;
    const driverZ = BELT_W / 2 + 26;
    place(box(20, 6, 14, darkGrey), X(driverX), BASE_Y + 3, driverZ); // standoffs
    place(box(28, 1.6, 22, driverRed), X(driverX), BASE_Y + 6.8, driverZ);
    for (let i = 0; i < 6; i += 1) {
      place(box(1.4, 8, 12, steel), X(driverX - 5 + i * 2), BASE_Y + 11.6, driverZ);
    }
    callout("A4988 Driver", "(Stepper Motor Driver)", X(driverX - 20), BASE_Y + 30, driverZ + 46);

    // Wires: driver to Pi (colours as on the prototype), driver to stepper.
    const wire = (points: THREE.Vector3[], colour: number, radius = 1.1) => {
      const mesh = new THREE.Mesh(
        track(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(points), 48, radius, 8, false)),
        standard({ color: colour, roughness: 0.5 })
      );
      mesh.castShadow = true;
      scene.add(mesh);
    };
    [0xdc2626, 0xf59e0b, 0x7c3aed, 0xea580c].forEach((colour, i) => {
      wire([
        new THREE.Vector3(X(driverX - 12), BASE_Y + 8, driverZ - 8 + i * 2.6),
        new THREE.Vector3(X(driverX - 24), BASE_Y + 24 + i * 2, driverZ - 30),
        new THREE.Vector3(X(piX - 34), BASE_Y + 40 + i * 3, piZ + 20),
        new THREE.Vector3(X(piX - 30 + i * 3), BASE_Y + 60, piZ + 3),
      ], colour);
    });
    wire([
      new THREE.Vector3(X(driverX - 12), BASE_Y + 8, driverZ - 2),
      new THREE.Vector3(X(driverX - 40), BASE_Y + 3, -BELT_W / 2 - 60),
      new THREE.Vector3(X(uprightR), BASE_Y + 3, GANTRY_Z - 22),
      new THREE.Vector3(X(uprightL), BASE_Y + 3, GANTRY_Z - 22),
      new THREE.Vector3(X(nemaX), CARRIAGE_Y - 36, GANTRY_Z - 14),
      new THREE.Vector3(X(nemaX), CARRIAGE_Y - 20, rodZ - 8),
    ], 0x334155, 1.4);

    // ---------- boards ----------
    const loader = new THREE.TextureLoader();
    loader.setCrossOrigin("anonymous");
    const boardViews = new Map<string, BoardView>();
    const boardSide = standard({ color: 0x14532d, roughness: 0.7 });

    function createBoard(key: string, imageUrl: string, width: number, height: number) {
      const top = new THREE.MeshStandardMaterial({ color: 0x15803d, roughness: 0.55, metalness: 0.1 });
      // Simulator boards: a path on the simulator; photo playback: a full
      // backend URL or a data URL.
      const source = /^(https?:|data:|blob:)/.test(imageUrl) ? imageUrl : `${simUrl}${imageUrl}`;
      if (imageUrl) loader.load(source, (texture) => {
        texture.colorSpace = THREE.SRGBColorSpace;
        texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
        top.map = texture;
        top.color.set(0xffffff);
        top.needsUpdate = true;
      });
      const geometry = new THREE.BoxGeometry(width, BOARD_T, height);
      const mesh = new THREE.Mesh(geometry, [boardSide, boardSide, top, boardSide, boardSide, boardSide]);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      mesh.position.y = BOARD_T / 2;

      const edges = new THREE.LineSegments(
        new THREE.EdgesGeometry(geometry),
        new THREE.LineBasicMaterial({ color: COLORS.idle })
      );
      edges.position.y = BOARD_T / 2;

      const glow = new THREE.Mesh(
        new THREE.PlaneGeometry(width + 6, height + 6),
        new THREE.MeshBasicMaterial({ color: COLORS.idle, transparent: true, opacity: 0, depthWrite: false })
      );
      glow.rotation.x = -Math.PI / 2;
      glow.position.y = 0.08;

      const labelEl = boardLabelElement();
      const label = new CSS2DObject(labelEl);
      label.position.set(0, 14, height / 2 + 8);

      const group = new THREE.Group();
      group.add(mesh, edges, glow, label);
      scene.add(group);

      const view: BoardView = { group, edges, glow, label, labelEl, seen: 0 };
      boardViews.set(key, view);
      return view;
    }

    function disposeBoard(view: BoardView) {
      scene.remove(view.group);
      view.group.traverse((object) => {
        if (object instanceof THREE.Mesh || object instanceof THREE.LineSegments) {
          object.geometry.dispose();
          const materials = Array.isArray(object.material) ? object.material : [object.material];
          for (const material of materials) {
            if (material === boardSide) continue;
            (material as THREE.MeshStandardMaterial).map?.dispose();
            material.dispose();
          }
        }
      });
      view.label.element.remove();
    }

    /** What the board's label says about the station's progress. */
    function boardText(board: SimBoard, decision: string | null): string {
      const identified = board.identification?.board_id;
      const design = identified ? ` → ${identified}` : "";
      if (board.held) return `${board.sample_id} · HELD (${board.identification?.result ?? "not identified"})`;
      if (decision) return `${board.sample_id}${design} · ${decision}`;
      if (board.state === "SCANNING" && board.camera?.stage === "overview") {
        return board.identification?.status === "identifying"
          ? `${board.sample_id} · identifying…`
          : `${board.sample_id} · sweep frame ${board.camera.overview_frames.length + 1}`;
      }
      if (board.state === "SCANNING") {
        return `${board.sample_id}${design} · scanning ${board.camera?.captured ?? 0}/${board.camera?.total ?? 0}`;
      }
      return `${board.sample_id}${design}${board.inspecting ? " · inspecting…" : ""}`;
    }

    function setBoardLook(view: BoardView, board: SimBoard | null, decision: string | null, held = false) {
      const scanning = board?.state === "SCANNING";
      const sweeping = scanning && board?.camera?.stage === "overview";
      const colour = held
        ? COLORS.overview
        : decision && decision in COLORS
          ? COLORS[decision as keyof typeof COLORS]
          : sweeping ? COLORS.overview : scanning ? COLORS.scanning : COLORS.idle;
      (view.edges.material as THREE.LineBasicMaterial).color.setHex(colour);
      const glowMaterial = view.glow.material as THREE.MeshBasicMaterial;
      glowMaterial.color.setHex(colour);
      glowMaterial.opacity = decision || scanning ? 0.5 : 0;

      const text = board ? boardText(board, decision) : "";
      if (view.labelEl.textContent !== text) view.labelEl.textContent = text;
      view.labelEl.style.background =
        held || sweeping ? "rgba(109,40,217,0.92)"
          : decision === "PASS" ? "rgba(21,128,61,0.92)"
            : decision === "FAIL" ? "rgba(185,28,28,0.92)"
              : decision === "REVIEW" ? "rgba(180,83,9,0.92)"
                : scanning ? "rgba(29,78,216,0.92)" : "rgba(15,23,42,0.85)";
      view.label.visible = Boolean(board);
    }

    // ---------- camera presets ----------
    const stationMid = (stationStart + stationEnd) / 2;
    const presets: Record<ScenePreset, { position: THREE.Vector3; target: THREE.Vector3 }> = {
      overview: {
        position: new THREE.Vector3(X(centre - 40), 290, 700),
        target: new THREE.Vector3(X(centre + 40), 42, -40),
      },
      station: {
        position: new THREE.Vector3(X(stationMid - 50), 190, 250),
        target: new THREE.Vector3(X(stationMid), 45, -10),
      },
      sorter: {
        position: new THREE.Vector3(X(layout.sort_mm + 40), 180, 290),
        target: new THREE.Vector3(X(layout.sort_mm + 40), -5, 10),
      },
    };
    camera.position.copy(presets.overview.position);
    controls.target.copy(presets.overview.target);
    let presetSeen = presetRef.current.nonce;
    let flyTo: { position: THREE.Vector3; target: THREE.Vector3 } | null = null;
    controls.addEventListener("start", () => {
      flyTo = null;
    });

    // ---------- sizing ----------
    const resize = () => {
      const { clientWidth, clientHeight } = container;
      if (clientWidth === 0 || clientHeight === 0) return;
      renderer.setSize(clientWidth, clientHeight);
      labels.setSize(clientWidth, clientHeight);
      camera.aspect = clientWidth / clientHeight;
      camera.updateProjectionMatrix();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(container);
    resize();

    // ---------- animation ----------
    const clock = new THREE.Clock();
    let frame = 0;
    let lastCaptures = -1;
    let flashAge = 10;
    let cameraX = homeX;
    let generation = 0;
    updateChain(cameraX);

    const animate = () => {
      frame = requestAnimationFrame(animate);
      const dt = Math.min(clock.getDelta(), 0.1);
      generation += 1;

      for (const label of callouts) label.visible = labelsRef.current;

      if (presetRef.current.nonce !== presetSeen) {
        presetSeen = presetRef.current.nonce;
        flyTo = presets[presetRef.current.preset];
      }
      if (flyTo) {
        camera.position.lerp(flyTo.position, 1 - Math.exp(-4 * dt));
        controls.target.lerp(flyTo.target, 1 - Math.exp(-4 * dt));
        if (camera.position.distanceTo(flyTo.position) < 1) flyTo = null;
      }

      const { snapshot, at } = liveRef.current;

      if (snapshot) {
        const age = Math.min((performance.now() - at) / 1000, 0.06);
        const beltOn = snapshot.belt_running && !snapshot.paused;
        const speed = snapshot.layout.belt_speed_mm_s;

        if (beltOn) {
          beltMap.offset.x -= (speed * dt) / 10;
          for (const roller of rollers) roller.rotation.y -= (speed * dt) / ROLLER_R;
        }

        // IR sensor LED lights while a board is in front of it.
        const blocked = snapshot.boards.some(
          (b) => b.x_mm <= layout.ir_mm && layout.ir_mm <= b.x_mm + b.width_mm
        );
        irLedMat.emissiveIntensity = blocked ? 3 : 0.25;
        irBeamMat.opacity = blocked ? 0.55 : 0;

        if (lastCaptures >= 0 && snapshot.capture_count > lastCaptures) flashAge = 0;
        lastCaptures = snapshot.capture_count;
        flashAge += dt;

        const extension = snapshot.servo.extension;

        // Boards on the belt
        let scanningBoard: SimBoard | null = null;
        for (const board of snapshot.boards) {
          let view = boardViews.get(board.sample_id);
          const isNew = !view;
          if (!view) view = createBoard(board.sample_id, board.image_url, board.width_mm, board.height_mm);
          view.seen = generation;

          const moving = beltOn && ["TO_STATION", "TO_SORTER", "PASS_EXIT"].includes(board.state);
          let x = board.x_mm + (moving ? speed * age : 0) + board.width_mm / 2;
          let y = 0;
          let z = 0;
          let tilt = 0;

          if (board.state === "PASS_EXIT" && x > beltEnd) {
            // Off the belt end, down the chute into the PASS bin.
            const t = Math.min(1, (x - beltEnd) / (binX - beltEnd));
            x = beltEnd + t * (binX - beltEnd);
            y = t * (binY + 2);
            tilt = t < 1 ? -Math.atan2(chuteDrop, chuteRun) : 0;
          } else if (board.state === "REJECTING") {
            z = extension * (BELT_W / 2 + board.height_mm / 2 + 8);
          } else if (board.state === "REJECTED" || (board.state === "CONFIRMING" && board.tray === "FAIL")) {
            const stacked = snapshot.sorted.filter((s) => s.tray === "FAIL").length;
            x = sorterX;
            z = trayZ;
            y = trayY + 1 + Math.min(stacked, STACK_LIMIT) * STACK_STEP;
          }

          const g = view.group;
          if (isNew) g.position.set(X(x), y, z);
          g.position.x = ease(g.position.x, X(x), 22, dt);
          g.position.y = ease(g.position.y, y, 9, dt);
          g.position.z = ease(g.position.z, z, 10, dt);
          g.rotation.z = ease(g.rotation.z, tilt, 8, dt);
          g.rotation.y = ease(g.rotation.y, 0, 6, dt);

          setBoardLook(view, board, board.decision, board.held);
          if (board.state === "SCANNING") scanningBoard = board;
        }

        // Sorted boards stacked in the FAIL tray and the PASS bin.
        const counters = { PASS: 0, FAIL: 0 };
        const totals = { PASS: 0, FAIL: 0 };
        for (const item of snapshot.sorted) totals[item.tray] += 1;
        for (const item of snapshot.sorted) {
          if (snapshot.boards.some((b) => b.sample_id === item.sample_id)) continue;
          const index = counters[item.tray]++;
          const skip = totals[item.tray] - STACK_LIMIT;
          if (index < skip) continue;
          const level = index - Math.max(0, skip);

          const pass = item.tray === "PASS";
          const tx = pass ? X(binX) + ((level % 3) - 1) * 3 : X(sorterX) + ((level % 3) - 1) * 2.5;
          const ty = (pass ? binY : trayY) + 1 + level * STACK_STEP;
          const tz = pass ? 0 : trayZ;

          let view = boardViews.get(item.sample_id);
          if (!view) {
            view = createBoard(item.sample_id, item.image_url, item.width_mm, item.height_mm);
            view.group.position.set(tx, ty, tz);
          }
          view.seen = generation;
          const g = view.group;
          g.position.x = ease(g.position.x, tx, 6, dt);
          g.position.y = ease(g.position.y, ty, 6, dt);
          g.position.z = ease(g.position.z, tz, 6, dt);
          g.rotation.z = ease(g.rotation.z, 0, 8, dt);
          g.rotation.y = ease(g.rotation.y, ((level * 37) % 11) / 60 - 0.09, 4, dt);
          setBoardLook(view, null, item.decision, item.held);
        }

        for (const [key, view] of boardViews) {
          if (view.seen !== generation) {
            disposeBoard(view);
            boardViews.delete(key);
          }
        }

        // Camera carriage follows its window over the scanned board.
        const cam = scanningBoard?.camera ?? null;
        const fovWidth = cam?.fov_width_mm ?? 17.2;
        const fovHeight = snapshot.layout.fov_height_mm;
        const targetCameraX =
          scanningBoard && cam ? scanningBoard.x_mm + cam.x_mm + fovWidth / 2 : homeX;
        cameraX = ease(cameraX, targetCameraX, 12, dt);
        carriage.position.x = X(cameraX);
        updateChain(cameraX);
        cameraCallout.position.set(X(cameraX) + 40, CARRIAGE_Y + 30, rodZ);
        piCamCallout.position.set(X(cameraX) - 48, lensY + 2, 0);

        const showFov = Boolean(cam);
        const sweeping = cam?.stage === "overview";
        const fovColour = sweeping ? 0x8b5cf6 : 0x3b82f6;
        fovMaterial.color.setHex(fovColour);
        (frustumEdges.material as THREE.LineBasicMaterial).color.setHex(fovColour);
        (footprint.material as THREE.MeshBasicMaterial).color.setHex(fovColour);
        const coneHeight = lensY - BOARD_T;
        frustum.visible = frustumEdges.visible = footprint.visible = showFov;
        if (showFov) {
          for (const object of [frustum, frustumEdges]) {
            object.position.set(X(cameraX), lensY, 0);
            object.scale.set(fovWidth, coneHeight, fovHeight);
          }
          footprint.position.set(X(cameraX), BOARD_T + 0.3, 0);
          footprint.scale.set(fovWidth, fovHeight, 1);
        }
        const pulse = Math.exp(-flashAge * 7);
        (footprint.material as THREE.MeshBasicMaterial).opacity = 0.16 + 0.45 * pulse;
        fovMaterial.opacity = 0.05 + 0.16 * pulse;
        flash.intensity = showFov ? 3000 * pulse : 0;
        flash.position.set(X(cameraX), lensY - 2, 0);
        flash.target.position.set(X(cameraX), 0, 0);

        sweepTiles.forEach((tile, i) => {
          const frame = sweeping ? cam?.overview_frames[i] : undefined;
          tile.visible = Boolean(frame && scanningBoard);
          if (frame && scanningBoard) {
            tile.position.set(
              X(scanningBoard.x_mm + frame.x_mm + frame.width_mm / 2),
              BOARD_T + 0.15 + i * 0.01,
              0
            );
            tile.scale.set(frame.width_mm, fovHeight, 1);
          }
        });

        tiles.forEach((tile, i) => {
          const region = sweeping ? undefined : cam?.regions[i];
          tile.visible = Boolean(region && scanningBoard);
          if (region && scanningBoard) {
            tile.position.set(
              X(scanningBoard.x_mm + region.x_mm + region.width_mm / 2),
              BOARD_T + 0.2 + i * 0.01,
              0
            );
            tile.scale.set(region.width_mm, scanningBoard.height_mm, 1);
          }
        });

        // Servo pusher: from the gantry side across the belt.
        const baseZ = servoZ + 9;
        const paddleZ = baseZ + extension * (BELT_W + 4);
        paddle.position.set(X(sorterX), 6, paddleZ);
        const rodLength = Math.max(0.5, paddleZ - baseZ);
        pushRod.scale.set(1, rodLength, 1);
        pushRod.position.set(X(sorterX), 6, baseZ + rodLength / 2);
      }

      controls.update();
      renderer.render(scene, camera);
      labels.render(scene, camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      controls.dispose();
      for (const view of boardViews.values()) disposeBoard(view);
      boardViews.clear();
      scene.traverse((object) => {
        if (object instanceof CSS2DObject) object.element.remove();
      });
      for (const item of disposables) item.dispose();
      renderer.dispose();
      renderer.domElement.remove();
      labels.domElement.remove();
    };
  }, [layout, liveRef, simUrl]);

  return (
    <div
      ref={containerRef}
      className="relative h-[480px] w-full overflow-hidden rounded-xl ring-1 ring-foreground/10 sm:h-[600px]"
      aria-label="3D model of the inspection prototype"
      role="img"
    />
  );
}
