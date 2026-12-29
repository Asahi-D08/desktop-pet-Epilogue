from __future__ import annotations

import math
import random
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image


# Base sprite dimensions for Shinku (character/live2d/base.png, 734x1024 RGBA)
IMG_W = 734.0
IMG_H = 1024.0

# Exact anatomical landmarks measured on stand_calm.png (734x1024)
NECK = (345.0, 200.0)
FACE = (332.0, 136.0)
HIPS = (330.0, 455.0)
WAIST = (330.0, 425.0)
FEET = (355.0, 1015.0)
TIE_L = (265.0, 36.0)
TIE_R = (396.0, 30.0)
COAT_L_ROOT = (230.0, 455.0)
COAT_R_ROOT = (455.0, 505.0)

EXPRESSIONS = (
    "happy",
    "shy",
    "pout",
    "angry",
    "sad",
    "cry",
    "aggrieved",
    "surprised",
    "speechless",
)
FX_NAMES = (
    "feather",
    "hikari",
    "petal",
    "heart",
    "pancake",
    "coffee",
    "ribbon",
    "zzz",
    "note",
    "tear",
    "puff",
    "exclaim",
)
MAX_POKES = 4


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _smoothstep(e0: float, e1: float, x: float) -> float:
    if e0 == e1:
        return 1.0 if x >= e1 else 0.0
    t = _clamp((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@dataclass
class Spring:
    """Critically-damped / gentle second-order spring for calm, natural Live2D motion."""

    stiffness: float = 32.0
    damping: float = 10.5
    value: float = 0.0
    velocity: float = 0.0
    target: float = 0.0

    def step(self, dt: float) -> float:
        acc = (self.target - self.value) * self.stiffness - self.velocity * self.damping
        self.velocity += acc * dt
        self.value += self.velocity * dt
        return self.value

    def impulse(self, dv: float) -> None:
        self.velocity += dv


@dataclass
class PokeDeformer:
    """Soft, single-dimple Gaussian cheek poke without unnatural rapid vibration."""

    x: float
    y: float
    dir_x: float
    dir_y: float
    radius: float = 42.0
    age: float = 0.0
    duration: float = 0.85

    def delta(self) -> tuple[float, float]:
        if self.age >= self.duration:
            return (0.0, 0.0)
        # Smooth push-in peaking around 0.14s, then gently relaxing back to 0
        t = self.age / 0.14
        amp = t * math.exp(1.0 - t) if t < 6.0 else 0.0
        fade = 1.0 - _smoothstep(self.duration * 0.65, self.duration, self.age)
        k = amp * fade
        return (self.dir_x * k, self.dir_y * k)

    @property
    def alive(self) -> bool:
        return self.age < self.duration


@dataclass
class FxParticle:
    """Poetic, slow-moving visual-novel particle with motion tailored to each motif."""

    kind: str
    x: float
    y: float
    vx: float
    vy: float
    size: float = 48.0
    rot: float = 0.0
    vrot: float = 0.0
    age: float = 0.0
    life: float = 2.4
    wobble_phase: float = 0.0
    wobble_amp: float = 10.0
    wobble_freq: float = 1.8
    max_alpha: float = 0.88
    style: str = "float"  # "drift" (feather/petal), "twinkle" (hikari), "drop" (tear), "float" (others)

    def step(self, dt: float) -> None:
        self.age += dt
        if self.style == "drift":
            # Graceful wind-carried falling drift (like feathers & petals in Irotoridori no Sekai)
            sway = math.sin(self.age * self.wobble_freq + self.wobble_phase)
            self.x += (self.vx + sway * self.wobble_amp) * dt
            self.y += (self.vy + abs(sway) * 4.5) * dt
            self.rot = math.cos(self.age * self.wobble_freq + self.wobble_phase) * 0.28 + self.vrot
        elif self.style == "drop":
            self.x += self.vx * dt
            self.y += self.vy * dt
            self.vy += 12.0 * dt
        else:
            self.x += (self.vx + math.sin(self.age * self.wobble_freq + self.wobble_phase) * self.wobble_amp) * dt
            self.y += self.vy * dt
            self.vy *= max(0.0, 1.0 - 0.38 * dt)
            self.rot += self.vrot * dt

    @property
    def alive(self) -> bool:
        return self.age < self.life

    def alpha_and_scale(self) -> tuple[float, float]:
        t = _clamp(self.age / max(self.life, 1e-4), 0.0, 1.0)
        if t < 0.20:
            p = _smoothstep(0.0, 0.20, t)
            scale = 0.68 + 0.32 * p
            alpha = p
        elif t > 0.65:
            p = _smoothstep(0.65, 1.0, t)
            scale = 1.0 - 0.08 * p
            alpha = 1.0 - p
        else:
            scale = 1.0
            alpha = 1.0
        if self.style == "twinkle":
            tw = 0.74 + 0.26 * math.sin(self.age * 3.4 + self.wobble_phase)
            alpha *= tw
            scale *= 0.94 + 0.10 * math.sin(self.age * 2.8 + self.wobble_phase)
        return (_clamp(alpha * self.max_alpha, 0.0, 1.0), max(0.25, scale))


@dataclass
class RigMesh:
    """Subdivided 2D triangle mesh with precomputed per-vertex Live2D deformer weights."""

    vertex_bytes: bytes
    vertex_count: int
    stride_floats: int = 14  # pos(2), uv(2), w1(4), w2(4), w3(2)


def compute_vertex_weights(x: float, y: float) -> tuple[float, ...]:
    """Compute smooth, anatomically restrained per-vertex weights for stand_calm.png (734x1024).

    Carefully separates free-hanging hair tips and lower coat hems from shoulders,
    sleeves, face boundaries, and legs/boots so motion looks organic and never jelly-like.
    """
    # 1. Head mask: cohesive across full head + bangs + upper hair ties so bangs never shear
    head_y = 1.0 - _smoothstep(178.0, 224.0, y)
    head_x_l = _smoothstep(205.0, 260.0, x)
    head_x_r = 1.0 - _smoothstep(410.0, 465.0, x)
    w_head = _clamp(head_y * head_x_l * head_x_r, 0.0, 1.0)

    # 2. Gentle 2.5D spherical dome parallax on inner face
    dfx = (x - FACE[0]) / 74.0
    dfy = (y - FACE[1]) / 62.0
    d_face = math.sqrt(dfx * dfx + dfy * dfy)
    w_dome = (1.0 - _smoothstep(0.25, 1.0, d_face)) * w_head

    # 3. Upper chest / shoulders breathing (smooth, zero discontinuity at neck/waist)
    dux = (x - 332.0) / 155.0
    duy = (y - 285.0) / 145.0
    d_upper = math.sqrt(dux * dux + duy * duy)
    w_upper = (1.0 - _smoothstep(0.2, 1.05, d_upper)) * (1.0 - _smoothstep(415.0, 475.0, y))

    # 4. Upper-body sway around hips (legs & boots stay 100% anchored)
    w_body = _smoothstep(540.0, 190.0, y)

    # 5. Left twin-tail free tips (strictly left of coat sleeve x < 215 below y=250)
    in_hl_x = 1.0 - _smoothstep(185.0, 245.0, x)
    in_hl_y = _smoothstep(22.0, 75.0, y) * (1.0 - _smoothstep(420.0, 480.0, y))
    sleeve_l = _smoothstep(245.0, 300.0, y) * _smoothstep(168.0, 220.0, x)
    hl_dist = math.hypot(x - TIE_L[0], y - TIE_L[1])
    w_hair_l = (
        in_hl_x
        * in_hl_y
        * (1.0 - w_head * 0.9)
        * (1.0 - sleeve_l * 0.95)
        * (_clamp(hl_dist / 390.0, 0.0, 1.05) ** 1.45)
    )

    # 6. Right twin-tail free tips (strictly outside white coat shoulder/sleeve)
    in_hr_x = _smoothstep(420.0, 485.0, x)
    in_hr_y = _smoothstep(18.0, 70.0, y) * (1.0 - _smoothstep(455.0, 505.0, y))
    sleeve_r = _smoothstep(235.0, 290.0, y) * (1.0 - _smoothstep(525.0, 580.0, x))
    hr_dist = math.hypot(x - TIE_R[0], y - TIE_R[1])
    w_hair_r = (
        in_hr_x
        * in_hr_y
        * (1.0 - w_head * 0.9)
        * (1.0 - sleeve_r * 0.98)
        * (_clamp(hr_dist / 400.0, 0.0, 1.05) ** 1.45)
    )

    # 7. Billowing left white coat flap (strictly left of legs/boots x < 245)
    in_cl_x = 1.0 - _smoothstep(185.0, 242.0, x)
    in_cl_y = _smoothstep(445.0, 525.0, y)
    cl_dist = math.hypot(x - COAT_L_ROOT[0], y - COAT_L_ROOT[1])
    w_coat_l = in_cl_x * in_cl_y * (_clamp(cl_dist / 450.0, 0.0, 1.05) ** 1.4)

    # 8. Billowing right white coat flap (strictly right of right leg/boot x > 468)
    in_cr_x = _smoothstep(468.0, 532.0, x)
    in_cr_y = _smoothstep(480.0, 560.0, y)
    cr_dist = math.hypot(x - COAT_R_ROOT[0], y - COAT_R_ROOT[1])
    w_coat_r = in_cr_x * in_cr_y * (_clamp(cr_dist / 450.0, 0.0, 1.05) ** 1.4)

    # 9. Red pleated skirt (gentle subtle sway)
    in_sk_x = _smoothstep(195.0, 240.0, x) * (1.0 - _smoothstep(388.0, 435.0, x))
    in_sk_y = _smoothstep(425.0, 495.0, y) * (1.0 - _smoothstep(548.0, 585.0, y))
    w_skirt = in_sk_x * in_sk_y

    # 10. Upper hair root follow so upper twin-tail bows stay attached to crown
    crown_y = 1.0 - _smoothstep(75.0, 145.0, y)
    crown_x = _smoothstep(175.0, 235.0, x) * (1.0 - _smoothstep(435.0, 505.0, x))
    w_head_hair = _clamp(crown_y * crown_x * (1.0 - w_head), 0.0, 1.0)

    return (
        w_head,
        w_dome,
        w_upper,
        w_body,
        w_hair_l,
        w_hair_r,
        w_coat_l,
        w_coat_r,
        w_skirt,
        w_head_hair,
    )


def build_rig_mesh(cols: int = 44, rows: int = 60) -> RigMesh:
    """Build a subdivided 2D triangle-list mesh with packed per-vertex deformer weights."""
    grid: list[tuple[float, ...]] = []
    for r in range(rows + 1):
        v = r / rows
        y = v * IMG_H
        for c in range(cols + 1):
            u = c / cols
            x = u * IMG_W
            w = compute_vertex_weights(x, y)
            grid.append((x, y, u, v, *w))

    verts = array("f")
    stride = cols + 1
    tri_verts = 0
    for r in range(rows):
        for c in range(cols):
            i0 = r * stride + c
            i1 = i0 + 1
            i2 = i0 + stride
            i3 = i2 + 1
            for idx in (i0, i2, i1, i1, i2, i3):
                verts.extend(grid[idx])
            tri_verts += 6

    return RigMesh(
        vertex_bytes=verts.tobytes(),
        vertex_count=tri_verts,
    )


class AlphaHitMap:
    """Downsampled alpha lookup table for pixel-accurate transparent hit-testing."""

    def __init__(self, image_path: Path, scale: int = 4) -> None:
        self.scale = scale
        with Image.open(image_path) as im:
            rgba = im.convert("RGBA")
            self.w = max(1, rgba.width // scale)
            self.h = max(1, rgba.height // scale)
            alpha = rgba.getchannel("A").resize((self.w, self.h), Image.Resampling.BILINEAR)
            self._data = alpha.tobytes()

    def is_opaque(self, img_x: float, img_y: float, threshold: int = 24) -> bool:
        ix = int(img_x / self.scale)
        iy = int(img_y / self.scale)
        if ix < 0 or iy < 0 or ix >= self.w or iy >= self.h:
            return False
        return self._data[iy * self.w + ix] >= threshold


@dataclass
class ShinkuRigState:
    """Calm, natural, critically-damped Live2D spring-physics state machine."""

    # Gaze & head motion (unhurried, silky follow)
    angle_x: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=10.2))
    angle_y: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=10.2))
    roll: Spring = field(default_factory=lambda: Spring(stiffness=26.0, damping=9.8))

    # Subtle upper-body sway
    body_x: Spring = field(default_factory=lambda: Spring(stiffness=18.0, damping=8.4))
    body_roll: Spring = field(default_factory=lambda: Spring(stiffness=18.0, damping=8.4))

    # Gentle cushioned squash & mini-hop anchored at feet
    squash: Spring = field(default_factory=lambda: Spring(stiffness=56.0, damping=12.5))
    hop: Spring = field(default_factory=lambda: Spring(stiffness=64.0, damping=13.5))

    # Twin-tail gentle pendulum physics + direct pull offsets
    hair_l: Spring = field(default_factory=lambda: Spring(stiffness=16.0, damping=6.2))
    hair_r: Spring = field(default_factory=lambda: Spring(stiffness=15.0, damping=6.0))
    hair_l_drag_x: Spring = field(default_factory=lambda: Spring(stiffness=34.0, damping=9.5))
    hair_l_drag_y: Spring = field(default_factory=lambda: Spring(stiffness=34.0, damping=9.5))
    hair_r_drag_x: Spring = field(default_factory=lambda: Spring(stiffness=34.0, damping=9.5))
    hair_r_drag_y: Spring = field(default_factory=lambda: Spring(stiffness=34.0, damping=9.5))

    # Billowing white coat flaps & skirt (slow, graceful drift)
    coat_l: Spring = field(default_factory=lambda: Spring(stiffness=12.0, damping=5.4))
    coat_r: Spring = field(default_factory=lambda: Spring(stiffness=11.5, damping=5.2))
    coat_l_pull_x: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=8.5))
    coat_l_pull_y: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=8.5))
    coat_r_pull_x: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=8.5))
    coat_r_pull_y: Spring = field(default_factory=lambda: Spring(stiffness=28.0, damping=8.5))
    skirt: Spring = field(default_factory=lambda: Spring(stiffness=22.0, damping=7.8))

    # Time, calm breathing (~5.3s/cycle), crisp blinking, natural lip-sync
    time: float = 0.0
    breath: float = 0.0
    breath_rate: float = 0.19  # Hz (~5.3 seconds per full calm breath)
    eye_open: float = 1.0
    mouth_open: float = 0.0
    speaking: bool = False
    bgm_playing: bool = False

    # Gaze target from global mouse cursor (-1..1)
    gaze_x: float = 0.0
    gaze_y: float = 0.0

    # Active expression cross-fade weights (all 0 => base calm)
    expr_target: str = "calm"
    expr_hold: float = 0.0
    expr_weights: dict[str, float] = field(default_factory=lambda: {e: 0.0 for e in EXPRESSIONS})

    # Local cheek pokes & floating FX sprites
    pokes: list[PokeDeformer] = field(default_factory=list)
    particles: list[FxParticle] = field(default_factory=list)

    # Internal timers
    _blink_timer: float = 3.8
    _blink_phase: float = -1.0
    _double_blink: bool = False
    _fidget_timer: float = 18.0
    _fidget_offset_x: float = 0.0
    _fidget_offset_y: float = 0.0
    _fidget_roll: float = 0.0
    _fidget_active: float = 0.0
    _bgm_note_timer: float = 7.0
    _ambient_fx_timer: float = 11.0
    _idle_elapsed: float = 0.0
    _sleepy: bool = False
    _sleep_zzz_timer: float = 0.0
    _prev_angle_x: float = 0.0
    _prev_body_x: float = 0.0

    def set_expression(self, expr: str, hold_seconds: float = 4.2) -> None:
        self.expr_target = expr if expr in EXPRESSIONS else "calm"
        self.expr_hold = hold_seconds if self.expr_target != "calm" else 0.0
        self._idle_elapsed = 0.0
        self._sleepy = False

    def wake_up(self) -> None:
        self._idle_elapsed = 0.0
        if self._sleepy:
            self._sleepy = False
            self.hop.impulse(0.08)
            self.squash.impulse(-0.10)

    def add_poke(self, x: float, y: float, dir_x: float, dir_y: float, radius: float = 42.0) -> None:
        self.pokes.append(PokeDeformer(x=x, y=y, dir_x=dir_x, dir_y=dir_y, radius=radius))
        if len(self.pokes) > MAX_POKES:
            self.pokes = self.pokes[-MAX_POKES:]

    def spawn_fx(
        self,
        kind: str,
        x: float,
        y: float,
        count: int = 1,
        spread_x: float = 58.0,
        spread_y: float = 28.0,
        size: float = 52.0,
    ) -> None:
        if kind not in FX_NAMES:
            return
        for _ in range(count):
            px = _clamp(x + random.uniform(-spread_x, spread_x), 45.0, IMG_W - 45.0)
            py = _clamp(y + random.uniform(-spread_y, spread_y), 35.0, IMG_H - 90.0)
            if kind in ("feather", "petal"):
                self.particles.append(
                    FxParticle(
                        kind=kind,
                        x=px,
                        y=py,
                        vx=random.uniform(-12.0, 14.0),
                        vy=random.uniform(16.0, 28.0),
                        size=size * random.uniform(0.92, 1.18),
                        rot=random.uniform(-0.35, 0.35),
                        vrot=random.uniform(-0.22, 0.22),
                        life=random.uniform(3.2, 4.4),
                        wobble_phase=random.uniform(0.0, math.tau),
                        wobble_amp=random.uniform(18.0, 30.0),
                        wobble_freq=random.uniform(1.25, 1.65),
                        max_alpha=0.84,
                        style="drift",
                    )
                )
            elif kind == "hikari":
                self.particles.append(
                    FxParticle(
                        kind=kind,
                        x=px,
                        y=py,
                        vx=random.uniform(-8.0, 8.0),
                        vy=random.uniform(-22.0, -11.0),
                        size=size * random.uniform(0.95, 1.25),
                        rot=random.uniform(-0.12, 0.12),
                        vrot=random.uniform(-0.08, 0.08),
                        life=random.uniform(2.5, 3.4),
                        wobble_phase=random.uniform(0.0, math.tau),
                        wobble_amp=random.uniform(5.0, 10.0),
                        wobble_freq=1.5,
                        max_alpha=0.90,
                        style="twinkle",
                    )
                )
            elif kind == "tear":
                self.particles.append(
                    FxParticle(
                        kind=kind,
                        x=px,
                        y=py,
                        vx=random.uniform(-5.0, 5.0),
                        vy=random.uniform(16.0, 24.0),
                        size=size * random.uniform(0.85, 1.05),
                        rot=0.0,
                        vrot=0.0,
                        life=random.uniform(1.7, 2.2),
                        max_alpha=0.86,
                        style="drop",
                    )
                )
            else:
                self.particles.append(
                    FxParticle(
                        kind=kind,
                        x=px,
                        y=py,
                        vx=random.uniform(-9.0, 9.0),
                        vy=random.uniform(-32.0, -18.0),
                        size=size * random.uniform(0.88, 1.12),
                        rot=random.uniform(-0.10, 0.10),
                        vrot=random.uniform(-0.12, 0.12),
                        life=random.uniform(2.1, 2.8),
                        wobble_phase=random.uniform(0.0, math.tau),
                        wobble_amp=random.uniform(4.0, 9.0),
                        wobble_freq=1.7,
                        max_alpha=0.90,
                        style="float",
                    )
                )
        if len(self.particles) > 20:
            self.particles = self.particles[-20:]

    def add_carry_inertia(self, dx_px: float, dy_px: float) -> None:
        """Gentle inertia on hair and coat while dragging the pet across the desktop."""
        ix = _clamp(dx_px * 0.006, -0.16, 0.16)
        iy = _clamp(dy_px * 0.003, -0.08, 0.08)
        self.hair_l.impulse(-ix * 1.3)
        self.hair_r.impulse(-ix * 1.3)
        self.coat_l.impulse(-ix * 1.5)
        self.coat_r.impulse(-ix * 1.5)
        self.skirt.impulse(-ix * 0.7)
        self.body_roll.impulse(-ix * 0.45)
        self.squash.impulse(-iy * 0.22)

    def trigger_landing(self) -> None:
        self.squash.impulse(-0.16)
        self.hair_l.impulse(0.20)
        self.hair_r.impulse(-0.20)
        self.coat_l.impulse(0.24)
        self.coat_r.impulse(-0.24)

    def hit_test(self, img_x: float, img_y: float, alpha_map: AlphaHitMap | None) -> str | None:
        """Map an image-space coordinate to a semantic Live2D hit zone."""
        if img_x < 0 or img_y < 0 or img_x >= IMG_W or img_y >= IMG_H:
            return None
        hx = img_x - self.angle_x.value * 6.0 - self.body_x.value * 6.0
        hy = img_y - self.angle_y.value * 4.5 + self.hop.value * IMG_H

        if alpha_map is not None:
            if not (alpha_map.is_opaque(img_x, img_y) or alpha_map.is_opaque(hx, hy)):
                return None

        if 248.0 <= hx <= 426.0 and 6.0 <= hy <= 106.0:
            return "head"
        if 266.0 <= hx <= 408.0 and 106.0 < hy <= 198.0:
            return "face"
        if hx < 268.0 and 18.0 <= hy <= 462.0:
            return "hair_l"
        if hx > 396.0 and 8.0 <= hy <= 482.0:
            return "hair_r"
        if 270.0 <= img_x <= 380.0 and 240.0 <= img_y <= 332.0:
            return "ribbon"
        if img_x < 245.0 and img_y >= 445.0:
            return "coat_l"
        if img_x > 468.0 and img_y >= 475.0:
            return "coat_r"
        if 194.0 <= img_x <= 432.0 and 418.0 <= img_y <= 568.0:
            return "skirt"
        return "body"

    def step(self, dt: float) -> None:
        dt = min(max(dt, 1e-4), 0.05)
        self.time += dt
        self._idle_elapsed += dt

        # Calm, natural breathing (~5.3s per breath)
        rate = 0.14 if self._sleepy else (0.23 if self.speaking else self.breath_rate)
        self.breath = math.sin(self.time * math.tau * rate)

        # Sleepy doze after 90s of quiet idle
        if not self.speaking and not self.bgm_playing and self._idle_elapsed > 90.0:
            self._sleepy = True
            self._sleep_zzz_timer -= dt
            if self._sleep_zzz_timer <= 0.0:
                self._sleep_zzz_timer = random.uniform(3.8, 5.5)
                self.spawn_fx("zzz", 408.0, 96.0, count=1, spread_x=14.0, spread_y=10.0, size=42.0)
        elif self.speaking:
            self._sleepy = False
            self._idle_elapsed = 0.0

        self._step_idle_fidget(dt)

        # Very slow, serene indoor breeze (~12s cycle)
        breeze = (
            math.sin(self.time * 0.52) * 0.014
            + math.sin(self.time * 0.87 + 1.4) * 0.006
        )
        bgm_sway = math.sin(self.time * 1.35) * 0.020 if self.bgm_playing else 0.0
        if self.bgm_playing:
            self._bgm_note_timer -= dt
            if self._bgm_note_timer <= 0.0:
                self._bgm_note_timer = random.uniform(6.5, 11.0)
                side = random.choice((205.0, 475.0))
                fx_kind = "note" if random.random() < 0.72 else "petal"
                self.spawn_fx(fx_kind, side, random.uniform(100.0, 195.0), count=1, spread_x=22.0, spread_y=16.0, size=46.0)

        # Subtle Irotoridori no Sekai / Hikari atmosphere: occasional single drifting feather or dawn mote
        if not self._sleepy:
            self._ambient_fx_timer -= dt
            if self._ambient_fx_timer <= 0.0:
                self._ambient_fx_timer = random.uniform(12.0, 20.0)
                if len(self.particles) < 3:
                    kind = "feather" if random.random() < 0.60 else "hikari"
                    ax_pos = random.choice((random.uniform(110.0, 230.0), random.uniform(440.0, 580.0)))
                    ay_pos = random.uniform(65.0, 175.0) if kind == "feather" else random.uniform(150.0, 320.0)
                    self.spawn_fx(kind, ax_pos, ay_pos, count=1, spread_x=18.0, spread_y=14.0, size=54.0)

        # Restrained gaze & head roll
        if self._sleepy:
            tx = math.sin(self.time * 0.30) * 0.08
            ty = 0.25 + math.sin(self.time * 0.35) * 0.05
            troll = 0.032 + math.sin(self.time * 0.30) * 0.015
        else:
            tx = _clamp(self.gaze_x * 0.72 + self._fidget_offset_x, -0.85, 0.85)
            ty = _clamp(self.gaze_y * 0.65 + self._fidget_offset_y, -0.75, 0.75)
            troll = _clamp(-tx * 0.035 + self._fidget_roll + bgm_sway * 0.45, -0.065, 0.065)

        self.angle_x.target = tx
        self.angle_y.target = ty
        self.roll.target = troll
        self.body_x.target = tx * 0.28 + bgm_sway * 0.6
        self.body_roll.target = -tx * 0.016 + bgm_sway * 0.3

        ax = self.angle_x.step(dt)
        self.angle_y.step(dt)
        self.roll.step(dt)
        bx = self.body_x.step(dt)
        self.body_roll.step(dt)

        self.squash.target = 0.0
        self.hop.target = 0.0
        self.squash.step(dt)
        self.hop.step(dt)

        # Subtle secondary inertia on hair, coat & skirt
        head_vel = (ax - self._prev_angle_x) / dt
        body_vel = (bx - self._prev_body_x) / dt
        self._prev_angle_x = ax
        self._prev_body_x = bx

        self.hair_l.target = -ax * 0.032 + breeze * 1.1 + bgm_sway * 0.65
        self.hair_r.target = -ax * 0.032 + breeze * 1.0 - math.sin(self.time * 0.62) * 0.008 + bgm_sway * 0.65
        self.hair_l.impulse(-head_vel * dt * 0.16)
        self.hair_r.impulse(-head_vel * dt * 0.16)

        self.coat_l.target = -bx * 0.055 + breeze * 1.45 + math.sin(self.time * 0.68) * 0.012
        self.coat_r.target = -bx * 0.055 + breeze * 1.35 + math.sin(self.time * 0.58 + 1.2) * 0.012
        self.coat_l.impulse(-body_vel * dt * 0.24)
        self.coat_r.impulse(-body_vel * dt * 0.24)
        self.skirt.target = -bx * 0.035 + breeze * 0.5 + bgm_sway * 0.35

        for sp in (
            self.hair_l,
            self.hair_r,
            self.hair_l_drag_x,
            self.hair_l_drag_y,
            self.hair_r_drag_x,
            self.hair_r_drag_y,
            self.coat_l,
            self.coat_r,
            self.coat_l_pull_x,
            self.coat_l_pull_y,
            self.coat_r_pull_x,
            self.coat_r_pull_y,
            self.skirt,
        ):
            sp.step(dt)

        self._step_blink(dt)

        # Natural, unhurried talking lip-sync (~2.2 syllables/sec)
        if self.speaking:
            syllable = (
                0.42
                + 0.34 * math.sin(self.time * 7.2)
                + 0.20 * math.sin(self.time * 11.4 + 0.8)
                + 0.10 * math.cos(self.time * 4.1)
            )
            target_mouth = _clamp(syllable, 0.0, 0.95)
            self.mouth_open += (target_mouth - self.mouth_open) * min(1.0, dt * 11.0)
        else:
            self.mouth_open += (0.0 - self.mouth_open) * min(1.0, dt * 12.0)

        # Clean, brisk expression transition (~140ms) so eyes never linger half-transparent
        if self.expr_hold > 0.0:
            self.expr_hold -= dt
            if self.expr_hold <= 0.0:
                self.expr_target = "calm"
        for name in EXPRESSIONS:
            tgt = 1.0 if name == self.expr_target else 0.0
            cur = self.expr_weights[name]
            step_rate = 14.0
            nxt = cur + (tgt - cur) * min(1.0, dt * step_rate)
            if abs(nxt - tgt) < 0.015:
                nxt = tgt
            self.expr_weights[name] = nxt

        for p in self.pokes:
            p.age += dt
        self.pokes = [p for p in self.pokes if p.alive]

        for fx in self.particles:
            fx.step(dt)
        self.particles = [fx for fx in self.particles if fx.alive]

    def _step_blink(self, dt: float) -> None:
        if self._sleepy:
            self.eye_open += (0.0 - self.eye_open) * min(1.0, dt * 4.0)
            return

        if self._blink_phase >= 0.0:
            self._blink_phase += dt
            # Crisp anime blink: 55ms close, 50ms hold closed, 75ms open (zero ghostly double-eye)
            t_close = 0.055
            t_hold = 0.105
            t_total = 0.180
            if self._blink_phase >= t_total:
                self._blink_phase = -1.0
                self.eye_open = 1.0
                if self._double_blink:
                    self._double_blink = False
                    self._blink_timer = 0.18
                else:
                    self._blink_timer = random.uniform(3.8, 7.2)
            elif self._blink_phase < t_close:
                self.eye_open = 1.0 - _smoothstep(0.0, t_close, self._blink_phase)
            elif self._blink_phase < t_hold:
                self.eye_open = 0.0
            else:
                self.eye_open = _smoothstep(t_hold, t_total, self._blink_phase)
        else:
            self.eye_open += (1.0 - self.eye_open) * min(1.0, dt * 16.0)
            self._blink_timer -= dt
            if self._blink_timer <= 0.0:
                self._blink_phase = 0.0
                self._double_blink = random.random() < 0.16

    def _step_idle_fidget(self, dt: float) -> None:
        if self._fidget_active > 0.0:
            self._fidget_active -= dt
            if self._fidget_active <= 0.0:
                self._fidget_offset_x = 0.0
                self._fidget_offset_y = 0.0
                self._fidget_roll = 0.0
            return

        self._fidget_timer -= dt
        if self._fidget_timer <= 0.0:
            self._fidget_timer = random.uniform(18.0, 32.0)
            if self._sleepy:
                return
            kind = random.choice(("glance", "tilt"))
            if kind == "glance":
                self._fidget_offset_x = random.uniform(-0.22, 0.22)
                self._fidget_offset_y = random.uniform(-0.10, 0.08)
                self._fidget_roll = random.uniform(-0.022, 0.022)
                self._fidget_active = random.uniform(2.6, 4.2)
            else:
                self._fidget_roll = random.choice((-0.036, 0.036))
                self._fidget_active = 2.8

    def top_expressions(self) -> tuple[tuple[str, float], tuple[str, float]]:
        ranked = sorted(self.expr_weights.items(), key=lambda kv: kv[1], reverse=True)
        e1 = ranked[0] if ranked and ranked[0][1] > 0.005 else ("", 0.0)
        e2 = ranked[1] if len(ranked) > 1 and ranked[1][1] > 0.005 else ("", 0.0)
        return (e1, e2)
