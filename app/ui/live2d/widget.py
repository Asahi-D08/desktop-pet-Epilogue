from __future__ import annotations

import math
from array import array
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QImage, QMouseEvent, QSurfaceFormat
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from app.ui.live2d.reactions import ReactionOutcome, ShinkuReactionController
from app.ui.live2d.rig import (
    EXPRESSIONS,
    FACE,
    FX_NAMES,
    IMG_H,
    IMG_W,
    MAX_POKES,
    AlphaHitMap,
    ShinkuRigState,
    build_rig_mesh,
)


GL_COLOR_BUFFER_BIT = 0x00004000
GL_BLEND = 0x0BE2
GL_ONE = 1
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_TRIANGLES = 0x0004
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0

# Tight viewport padding so Shinku gets maximum crisp pixel resolution inside the widget
PAD_X_FRAC = 0.045
PAD_TOP_FRAC = 0.04
PAD_BOT_FRAC = 0.015

CHAR_VERT_GLSL = """#version 330 core
layout(location = 0) in vec2 a_pos;
layout(location = 1) in vec2 a_uv;
layout(location = 2) in vec4 a_w1; // head, dome, upper, body
layout(location = 3) in vec4 a_w2; // hair_l, hair_r, coat_l, coat_r
layout(location = 4) in vec2 a_w3; // skirt, head_hair

uniform vec2 u_img_size;
uniform vec2 u_view_size;
uniform float u_time;

uniform vec2 u_angle;       // head turn X, Y (-1..1)
uniform float u_roll;       // head roll radians
uniform vec2 u_body;        // bodyX, bodyRoll
uniform float u_breath;     // -1..1
uniform float u_squash;
uniform float u_hop;

uniform vec2 u_hair_ang;    // hair_l, hair_r
uniform vec2 u_hair_l_drag; // px
uniform vec2 u_hair_r_drag; // px

uniform vec2 u_coat_ang;    // coat_l, coat_r
uniform vec2 u_coat_l_pull; // px
uniform vec2 u_coat_r_pull; // px
uniform float u_skirt_ang;

uniform vec3 u_poke_pos[4];   // (x, y, radius)
uniform vec2 u_poke_delta[4]; // (dx, dy)

out vec2 v_uv;

vec2 rot2(vec2 p, vec2 pivot, float ang) {
    float c = cos(ang);
    float s = sin(ang);
    vec2 d = p - pivot;
    return pivot + vec2(d.x * c - d.y * s, d.x * s + d.y * c);
}

void main() {
    v_uv = a_uv;
    vec2 p = a_pos;

    float w_head = a_w1.x;
    float w_dome = a_w1.y;
    float w_upper = a_w1.z;
    float w_body = a_w1.w;

    float w_hair_l = a_w2.x;
    float w_hair_r = a_w2.y;
    float w_coat_l = a_w2.z;
    float w_coat_r = a_w2.w;

    float w_skirt = a_w3.x;
    float w_head_hair = a_w3.y;

    // 1. Calm, natural breathing (subtle chest lift & ribcage expansion)
    vec2 chest = vec2(332.0, 285.0);
    p = chest + (p - chest) * (1.0 + u_breath * 0.0065 * w_upper);
    p.y -= u_breath * 2.4 * w_upper;

    // 2. Restrained, cohesive head turn + gentle 2.5D face parallax (zero eye/bang distortion)
    vec2 neck = vec2(345.0, 200.0);
    vec2 face = vec2(332.0, 136.0);
    float head_follow = clamp(w_head + w_head_hair * 0.65, 0.0, 1.0);
    p = rot2(p, neck, u_roll * head_follow);
    p.x = face.x + (p.x - face.x) * (1.0 - abs(u_angle.x) * 0.016 * w_head);
    p += vec2(u_angle.x * 5.2, u_angle.y * 3.8) * head_follow;
    p += vec2(u_angle.x * 4.0, u_angle.y * 2.8) * w_dome;

    // 3. Slow, silky twin-tail drift + direct drag bend
    vec2 tie_l = vec2(265.0, 36.0);
    vec2 tie_r = vec2(396.0, 30.0);
    float hl_wave = sin(u_time * 0.68 + p.y * 0.011) * 0.008;
    float hr_wave = sin(u_time * 0.62 + p.y * 0.011 + 1.3) * 0.008;
    p = rot2(p, tie_l, (u_hair_ang.x + hl_wave) * w_hair_l);
    p += u_hair_l_drag * w_hair_l;
    p = rot2(p, tie_r, (u_hair_ang.y + hr_wave) * w_hair_r);
    p += u_hair_r_drag * w_hair_r;

    // 4. Slow, graceful billowing white coat tips + subtle skirt sway
    vec2 coat_l = vec2(230.0, 455.0);
    vec2 coat_r = vec2(455.0, 505.0);
    vec2 waist = vec2(330.0, 425.0);
    float cl_wave = sin(u_time * 0.58 + p.y * 0.009) * 0.011;
    float cr_wave = sin(u_time * 0.52 + p.y * 0.009 + 1.6) * 0.011;
    p = rot2(p, coat_l, (u_coat_ang.x + cl_wave) * w_coat_l);
    p += u_coat_l_pull * w_coat_l;
    p = rot2(p, coat_r, (u_coat_ang.y + cr_wave) * w_coat_r);
    p += u_coat_r_pull * w_coat_r;
    p = rot2(p, waist, u_skirt_ang * w_skirt);

    // 5. Gentle upper-body sway around hips (legs & boots stay 100% planted)
    vec2 hips = vec2(330.0, 455.0);
    p = rot2(p, hips, u_body.y * w_body);
    p.x += u_body.x * 6.5 * w_body;

    // 6. Soft local Gaussian cheek pokes
    for (int i = 0; i < 4; ++i) {
        float r = u_poke_pos[i].z;
        if (r > 0.5) {
            vec2 d = p - u_poke_pos[i].xy;
            float g = exp(-dot(d, d) / (2.0 * r * r));
            p += u_poke_delta[i] * g;
        }
    }

    // 7. Gentle cushioned squash & mini-hop anchored at feet
    vec2 feet = vec2(355.0, 1015.0);
    float sq = clamp(u_squash, -0.06, 0.06);
    float sx = 1.0 - sq * 0.35;
    float sy = 1.0 + sq;
    p = feet + vec2((p.x - feet.x) * sx, (p.y - feet.y) * sy);
    p.y -= clamp(u_hop, -0.02, 0.05) * u_img_size.y;

    float pad_w = u_img_size.x * (1.0 + 2.0 * 0.045);
    float pad_h = u_img_size.y * (1.0 + 0.04 + 0.015);
    float scale = min(u_view_size.x / pad_w, u_view_size.y / pad_h);
    float draw_w = u_img_size.x * scale;
    float draw_h = u_img_size.y * scale;
    float ox = (u_view_size.x - draw_w) * 0.5;
    float oy = u_view_size.y - draw_h - u_img_size.y * 0.015 * scale;

    vec2 screen = vec2(ox + p.x * scale, oy + p.y * scale);
    vec2 ndc = vec2(
        (screen.x / u_view_size.x) * 2.0 - 1.0,
        1.0 - (screen.y / u_view_size.y) * 2.0
    );
    gl_Position = vec4(ndc, 0.0, 1.0);
}
"""

CHAR_FRAG_GLSL = """#version 330 core
in vec2 v_uv;

// All character textures are uploaded as PREMULTIPLIED RGBA8 with Linear filter (no blurry box mipmaps!)
uniform sampler2D u_base;
uniform sampler2D u_expr1;
uniform sampler2D u_expr2;
uniform sampler2D u_blink;
uniform sampler2D u_mouth;

uniform float u_w1;
uniform float u_w2;
uniform float u_blink_w;
uniform float u_mouth_w;

out vec4 fragColor;

// Adaptive 9-tap (3x3) footprint-aware supersampling on full-resolution Level-0 texture.
// Matches offline Pillow Lanczos crispness for thin anime lineart at any downscale ratio!
vec4 sample_aa(sampler2D tex, vec2 uv, vec2 du, vec2 dv) {
    vec4 s = texture(tex, uv) * 0.28;
    s += texture(tex, uv + du * 0.34) * 0.12;
    s += texture(tex, uv - du * 0.34) * 0.12;
    s += texture(tex, uv + dv * 0.34) * 0.12;
    s += texture(tex, uv - dv * 0.34) * 0.12;
    s += texture(tex, uv + (du + dv) * 0.32) * 0.06;
    s += texture(tex, uv + (du - dv) * 0.32) * 0.06;
    s += texture(tex, uv + (-du + dv) * 0.32) * 0.06;
    s += texture(tex, uv + (-du - dv) * 0.32) * 0.06;
    return s;
}

// Exact division-free premultiplied blend: patch.a = feather_mask * base.a,
// patch.rgb = expr_rgb * patch.a -> zero halo, zero white ring on feathered borders!
vec4 blend_patch(vec4 base_p, vec4 patch_p, float weight) {
    float a = clamp(patch_p.a * weight, 0.0, 1.0);
    if (a < 0.001) {
        return base_p;
    }
    float mask = clamp(a / max(base_p.a, 0.001), 0.0, 1.0);
    vec3 rgb = base_p.rgb * (1.0 - mask) + patch_p.rgb * weight;
    return vec4(clamp(rgb, vec3(0.0), vec3(base_p.a)), base_p.a);
}

vec4 eval_at(vec2 uv, vec2 du, vec2 dv, bool aa) {
    vec4 col = aa ? sample_aa(u_base, uv, du, dv) : texture(u_base, uv);
    if (col.a < 0.004) {
        return vec4(0.0);
    }
    if (u_w1 > 0.003) {
        vec4 p1 = aa ? sample_aa(u_expr1, uv, du, dv) : texture(u_expr1, uv);
        col = blend_patch(col, p1, u_w1);
    }
    if (u_w2 > 0.003) {
        vec4 p2 = aa ? sample_aa(u_expr2, uv, du, dv) : texture(u_expr2, uv);
        col = blend_patch(col, p2, u_w2);
    }
    if (u_blink_w > 0.003) {
        vec4 bl = aa ? sample_aa(u_blink, uv, du, dv) : texture(u_blink, uv);
        col = blend_patch(col, bl, u_blink_w);
    }
    if (u_mouth_w > 0.003) {
        vec4 mo = aa ? sample_aa(u_mouth, uv, du, dv) : texture(u_mouth, uv);
        col = blend_patch(col, mo, u_mouth_w);
    }
    return col;
}

void main() {
    vec2 du = dFdx(v_uv);
    vec2 dv = dFdy(v_uv);

    vec4 s = eval_at(v_uv, du, dv, true);
    if (s.a < 0.004) {
        discard;
    }
    // Gentle post-composite unsharp clarity on final image (zero edge artifact!)
    vec4 c0 = eval_at(v_uv, du, dv, false);
    vec3 sharp_rgb = clamp(s.rgb + (c0.rgb - s.rgb) * 0.22 * s.a, vec3(0.0), vec3(s.a));
    fragColor = vec4(sharp_rgb, s.a);
}
"""

FX_VERT_GLSL = """#version 330 core
layout(location = 0) in vec2 a_corner;
layout(location = 1) in vec2 a_uv;

uniform vec2 u_img_size;
uniform vec2 u_view_size;
uniform vec2 u_center;
uniform float u_size;
uniform float u_rot;

out vec2 v_uv;

void main() {
    v_uv = a_uv;
    float c = cos(u_rot);
    float s = sin(u_rot);
    vec2 local = a_corner * u_size;
    vec2 p = u_center + vec2(local.x * c - local.y * s, local.x * s + local.y * c);

    float pad_w = u_img_size.x * (1.0 + 2.0 * 0.045);
    float pad_h = u_img_size.y * (1.0 + 0.04 + 0.015);
    float scale = min(u_view_size.x / pad_w, u_view_size.y / pad_h);
    float draw_w = u_img_size.x * scale;
    float draw_h = u_img_size.y * scale;
    float ox = (u_view_size.x - draw_w) * 0.5;
    float oy = u_view_size.y - draw_h - u_img_size.y * 0.015 * scale;

    vec2 screen = vec2(ox + p.x * scale, oy + p.y * scale);
    vec2 ndc = vec2(
        (screen.x / u_view_size.x) * 2.0 - 1.0,
        1.0 - (screen.y / u_view_size.y) * 2.0
    );
    gl_Position = vec4(ndc, 0.0, 1.0);
}
"""

FX_FRAG_GLSL = """#version 330 core
in vec2 v_uv;
uniform sampler2D u_tex; // Premultiplied RGBA8
uniform float u_alpha;
out vec4 fragColor;

void main() {
    vec2 du = dFdx(v_uv);
    vec2 dv = dFdy(v_uv);
    vec4 col = texture(u_tex, v_uv) * 0.40
        + texture(u_tex, v_uv + du * 0.30) * 0.15
        + texture(u_tex, v_uv - du * 0.30) * 0.15
        + texture(u_tex, v_uv + dv * 0.30) * 0.15
        + texture(u_tex, v_uv - dv * 0.30) * 0.15;
    col *= u_alpha;
    if (col.a < 0.004) {
        discard;
    }
    fragColor = col;
}
"""


def configure_live2d_surface_format() -> None:
    """Call BEFORE QApplication() so QOpenGLWidget gets an 8-bit transparent framebuffer."""
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setAlphaBufferSize(8)
    fmt.setSamples(4)
    fmt.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(fmt)


class Live2DWidget(QOpenGLWidget):
    """Crisp, calm GPU-accelerated Live2D character widget with spring physics & touch feedback."""

    reaction_triggered = Signal(str, str)
    window_drag_started = Signal(QPoint)
    window_drag_moved = Signal(QPoint, int, int)
    window_drag_ended = Signal()
    double_clicked = Signal()
    hover_changed = Signal(bool)

    def __init__(self, assets_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assets_dir = assets_dir
        self.rig = ShinkuRigState()
        self.reactions = ShinkuReactionController()
        self._alpha_map = AlphaHitMap(assets_dir / "base.png") if (assets_dir / "base.png").exists() else None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, False)
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.NoPartialUpdate)
        self.setMouseTracking(True)

        self._char_prog: QOpenGLShaderProgram | None = None
        self._fx_prog: QOpenGLShaderProgram | None = None
        self._char_vao: QOpenGLVertexArrayObject | None = None
        self._char_vbo: QOpenGLBuffer | None = None
        self._char_vertex_count = 0
        self._fx_vao: QOpenGLVertexArrayObject | None = None
        self._fx_vbo: QOpenGLBuffer | None = None
        self._textures: dict[str, QOpenGLTexture] = {}
        self._fx_textures: dict[str, QOpenGLTexture] = {}
        self._u_char: dict[str, int] = {}
        self._u_fx: dict[str, int] = {}
        self._gl_ready = False

        self._press_zone: str | None = None
        self._press_global: QPoint | None = None
        self._last_global: QPoint | None = None
        self._press_img: tuple[float, float] = (0.0, 0.0)
        self._last_img: tuple[float, float] = (0.0, 0.0)
        self._mode: str = "none"
        self._max_pull_dist: float = 0.0
        self._hovered: bool = False

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)

    # ---- public API for PetWindow ----

    def set_active(self, active: bool) -> None:
        """Pause/resume the 60fps OpenGL animation timer (used by lite mode)."""
        if active:
            if not self._timer.isActive():
                self._timer.start(16)
        else:
            self._timer.stop()

    def set_emotion(self, emotion: str | None) -> None:
        self.reactions.apply_llm_emotion(self.rig, emotion)

    def set_speaking(self, speaking: bool) -> None:
        self.rig.speaking = speaking

    def set_bgm_playing(self, playing: bool) -> None:
        self.rig.bgm_playing = playing

    def trigger_zone_reaction(self, zone: str, img_x: float | None = None, img_y: float | None = None) -> ReactionOutcome:
        defaults = {
            "head": (335.0, 62.0),
            "face": (305.0, 148.0),
            "hair_l": (220.0, 145.0),
            "hair_r": (445.0, 130.0),
            "ribbon": (325.0, 285.0),
            "coat_l": (115.0, 660.0),
            "coat_r": (595.0, 690.0),
            "skirt": (315.0, 495.0),
            "body": (330.0, 360.0),
        }
        x, y = defaults.get(zone, (330.0, 360.0))
        if img_x is not None:
            x = img_x
        if img_y is not None:
            y = img_y
        outcome = self.reactions.on_zone_click(self.rig, zone, x, y)
        if outcome.line:
            self.reaction_triggered.emit(outcome.zone, outcome.line)
        return outcome

    # ---- coordinate mapping ----

    def _viewport_transform(self) -> tuple[float, float, float]:
        vw = max(1.0, float(self.width()))
        vh = max(1.0, float(self.height()))
        pad_w = IMG_W * (1.0 + 2.0 * PAD_X_FRAC)
        pad_h = IMG_H * (1.0 + PAD_TOP_FRAC + PAD_BOT_FRAC)
        scale = min(vw / pad_w, vh / pad_h)
        draw_w = IMG_W * scale
        draw_h = IMG_H * scale
        ox = (vw - draw_w) * 0.5
        oy = vh - draw_h - IMG_H * PAD_BOT_FRAC * scale
        return (scale, ox, oy)

    def _widget_to_image(self, pos: QPointF) -> tuple[float, float]:
        scale, ox, oy = self._viewport_transform()
        return ((pos.x() - ox) / scale, (pos.y() - oy) / scale)

    # ---- OpenGL lifecycle ----

    def _load_texture(self, path: Path) -> QOpenGLTexture | None:
        if not path.exists():
            return None
        # Manually premultiply RGB by alpha and pass as raw Format_RGBA8888 so
        # QOpenGLTexture uploads true premultiplied texels without Qt un-premultiplying them.
        with Image.open(path) as pil_im:
            premul = pil_im.convert("RGBA").convert("RGBa")
            w, h = premul.size
            raw = premul.tobytes()
        img = QImage(raw, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
        if img.isNull():
            return None
        tex = QOpenGLTexture(img, QOpenGLTexture.MipMapGeneration.DontGenerateMipMaps)
        tex.setMinificationFilter(QOpenGLTexture.Filter.Linear)
        tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
        tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        return tex

    def initializeGL(self) -> None:  # noqa: N802
        f = self.context().functions()
        f.glClearColor(0.0, 0.0, 0.0, 0.0)
        f.glEnable(GL_BLEND)
        f.glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)

        self._char_prog = QOpenGLShaderProgram(self)
        self._char_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, CHAR_VERT_GLSL)
        self._char_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, CHAR_FRAG_GLSL)
        if not self._char_prog.link():
            raise RuntimeError(f"Live2D character shader link failed: {self._char_prog.log()}")

        self._fx_prog = QOpenGLShaderProgram(self)
        self._fx_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, FX_VERT_GLSL)
        self._fx_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, FX_FRAG_GLSL)
        if not self._fx_prog.link():
            raise RuntimeError(f"Live2D FX shader link failed: {self._fx_prog.log()}")

        mesh = build_rig_mesh(cols=44, rows=60)
        self._char_vertex_count = mesh.vertex_count

        self._char_vao = QOpenGLVertexArrayObject(self)
        self._char_vao.create()
        self._char_vao.bind()

        self._char_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._char_vbo.create()
        self._char_vbo.bind()
        self._char_vbo.allocate(mesh.vertex_bytes, len(mesh.vertex_bytes))

        stride = mesh.stride_floats * 4
        self._char_prog.bind()
        self._char_prog.enableAttributeArray(0)
        self._char_prog.setAttributeBuffer(0, 0x1406, 0, 2, stride)
        self._char_prog.enableAttributeArray(1)
        self._char_prog.setAttributeBuffer(1, 0x1406, 2 * 4, 2, stride)
        self._char_prog.enableAttributeArray(2)
        self._char_prog.setAttributeBuffer(2, 0x1406, 4 * 4, 4, stride)
        self._char_prog.enableAttributeArray(3)
        self._char_prog.setAttributeBuffer(3, 0x1406, 8 * 4, 4, stride)
        self._char_prog.enableAttributeArray(4)
        self._char_prog.setAttributeBuffer(4, 0x1406, 12 * 4, 2, stride)
        self._char_prog.release()
        self._char_vao.release()

        quad = array(
            "f",
            [
                -0.5, -0.5, 0.0, 0.0,
                 0.5, -0.5, 1.0, 0.0,
                 0.5,  0.5, 1.0, 1.0,
                -0.5, -0.5, 0.0, 0.0,
                 0.5,  0.5, 1.0, 1.0,
                -0.5,  0.5, 0.0, 1.0,
            ],
        ).tobytes()
        self._fx_vao = QOpenGLVertexArrayObject(self)
        self._fx_vao.create()
        self._fx_vao.bind()
        self._fx_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._fx_vbo.create()
        self._fx_vbo.bind()
        self._fx_vbo.allocate(quad, len(quad))
        self._fx_prog.bind()
        self._fx_prog.enableAttributeArray(0)
        self._fx_prog.setAttributeBuffer(0, 0x1406, 0, 2, 16)
        self._fx_prog.enableAttributeArray(1)
        self._fx_prog.setAttributeBuffer(1, 0x1406, 8, 2, 16)
        self._fx_prog.release()
        self._fx_vao.release()

        tex_map = {
            "base": self.assets_dir / "base.png",
            "blink": self.assets_dir / "blink_closed.png",
            "mouth": self.assets_dir / "talk_open.png",
            **{e: self.assets_dir / f"expr_{e}.png" for e in EXPRESSIONS},
        }
        for key, path in tex_map.items():
            tex = self._load_texture(path)
            if tex is not None:
                self._textures[key] = tex

        fx_dir = self.assets_dir / "fx"
        for name in FX_NAMES:
            tex = self._load_texture(fx_dir / f"{name}.png")
            if tex is not None:
                self._fx_textures[name] = tex

        char_uniform_names = [
            "u_img_size", "u_view_size", "u_time",
            "u_angle", "u_roll", "u_body", "u_breath", "u_squash", "u_hop",
            "u_hair_ang", "u_hair_l_drag", "u_hair_r_drag",
            "u_coat_ang", "u_coat_l_pull", "u_coat_r_pull", "u_skirt_ang",
            "u_base", "u_expr1", "u_expr2", "u_blink", "u_mouth",
            "u_w1", "u_w2", "u_blink_w", "u_mouth_w",
            *[f"u_poke_pos[{i}]" for i in range(MAX_POKES)],
            *[f"u_poke_delta[{i}]" for i in range(MAX_POKES)],
        ]
        self._u_char = {name: self._char_prog.uniformLocation(name) for name in char_uniform_names}
        self._u_fx = {
            name: self._fx_prog.uniformLocation(name)
            for name in ("u_img_size", "u_view_size", "u_tex", "u_center", "u_size", "u_rot", "u_alpha")
        }

        self._gl_ready = "base" in self._textures

    def paintGL(self) -> None:  # noqa: N802
        f = self.context().functions()
        f.glClearColor(0.0, 0.0, 0.0, 0.0)
        f.glClear(GL_COLOR_BUFFER_BIT)
        if not self._gl_ready or self._char_prog is None or self._char_vao is None:
            return

        f.glEnable(GL_BLEND)
        f.glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)

        vw = max(1.0, float(self.width()))
        vh = max(1.0, float(self.height()))
        r = self.rig
        uc = self._u_char

        self._char_prog.bind()
        f.glUniform2f(uc["u_img_size"], IMG_W, IMG_H)
        f.glUniform2f(uc["u_view_size"], vw, vh)
        f.glUniform1f(uc["u_time"], float(r.time))
        f.glUniform2f(uc["u_angle"], float(r.angle_x.value), float(r.angle_y.value))
        f.glUniform1f(uc["u_roll"], float(r.roll.value))
        f.glUniform2f(uc["u_body"], float(r.body_x.value), float(r.body_roll.value))
        f.glUniform1f(uc["u_breath"], float(r.breath))
        f.glUniform1f(uc["u_squash"], float(r.squash.value))
        f.glUniform1f(uc["u_hop"], float(r.hop.value))

        f.glUniform2f(uc["u_hair_ang"], float(r.hair_l.value), float(r.hair_r.value))
        f.glUniform2f(uc["u_hair_l_drag"], float(r.hair_l_drag_x.value), float(r.hair_l_drag_y.value))
        f.glUniform2f(uc["u_hair_r_drag"], float(r.hair_r_drag_x.value), float(r.hair_r_drag_y.value))
        f.glUniform2f(uc["u_coat_ang"], float(r.coat_l.value), float(r.coat_r.value))
        f.glUniform2f(uc["u_coat_l_pull"], float(r.coat_l_pull_x.value), float(r.coat_l_pull_y.value))
        f.glUniform2f(uc["u_coat_r_pull"], float(r.coat_r_pull_x.value), float(r.coat_r_pull_y.value))
        f.glUniform1f(uc["u_skirt_ang"], float(r.skirt.value))

        for i in range(MAX_POKES):
            if i < len(r.pokes):
                pk = r.pokes[i]
                dx, dy = pk.delta()
                f.glUniform3f(uc[f"u_poke_pos[{i}]"], float(pk.x), float(pk.y), float(pk.radius))
                f.glUniform2f(uc[f"u_poke_delta[{i}]"], float(dx), float(dy))
            else:
                f.glUniform3f(uc[f"u_poke_pos[{i}]"], 0.0, 0.0, 0.0)
                f.glUniform2f(uc[f"u_poke_delta[{i}]"], 0.0, 0.0)

        (e1_name, e1_w), (e2_name, e2_w) = r.top_expressions()
        base_tex = self._textures["base"]
        tex1 = self._textures.get(e1_name, base_tex)
        tex2 = self._textures.get(e2_name, base_tex)
        blink_tex = self._textures.get("blink", base_tex)
        mouth_tex = self._textures.get("mouth", base_tex)

        # Suppress blink on expressions that already close her eyes (happy, shy, cry)
        closed_eye_w = (
            r.expr_weights.get("happy", 0.0)
            + r.expr_weights.get("shy", 0.0)
            + r.expr_weights.get("cry", 0.0)
        )
        # Attenuate mouth overlay on expressions that already have an open mouth (happy, angry, cry, surprised)
        open_mouth_w = (
            r.expr_weights.get("happy", 0.0)
            + r.expr_weights.get("angry", 0.0)
            + r.expr_weights.get("cry", 0.0)
            + r.expr_weights.get("surprised", 0.0)
        )
        blink_w = (1.0 - r.eye_open) * max(0.0, 1.0 - closed_eye_w * 1.15) if "blink" in self._textures else 0.0
        mouth_w = r.mouth_open * max(0.12, 1.0 - open_mouth_w * 0.88) if "mouth" in self._textures else 0.0

        for unit, tex, uname in (
            (0, base_tex, "u_base"),
            (1, tex1, "u_expr1"),
            (2, tex2, "u_expr2"),
            (3, blink_tex, "u_blink"),
            (4, mouth_tex, "u_mouth"),
        ):
            f.glActiveTexture(GL_TEXTURE0 + unit)
            f.glBindTexture(GL_TEXTURE_2D, tex.textureId())
            f.glUniform1i(uc[uname], unit)

        f.glUniform1f(uc["u_w1"], float(e1_w if e1_name in self._textures else 0.0))
        f.glUniform1f(uc["u_w2"], float(e2_w if e2_name in self._textures else 0.0))
        f.glUniform1f(uc["u_blink_w"], float(blink_w))
        f.glUniform1f(uc["u_mouth_w"], float(mouth_w))

        self._char_vao.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, self._char_vertex_count)
        self._char_vao.release()
        self._char_prog.release()

        if r.particles and self._fx_prog is not None and self._fx_vao is not None:
            uf = self._u_fx
            self._fx_prog.bind()
            f.glUniform2f(uf["u_img_size"], IMG_W, IMG_H)
            f.glUniform2f(uf["u_view_size"], vw, vh)
            self._fx_vao.bind()
            f.glActiveTexture(GL_TEXTURE0)
            for fx in r.particles:
                tex = self._fx_textures.get(fx.kind)
                if tex is None:
                    continue
                alpha, sc = fx.alpha_and_scale()
                f.glBindTexture(GL_TEXTURE_2D, tex.textureId())
                f.glUniform1i(uf["u_tex"], 0)
                f.glUniform2f(uf["u_center"], float(fx.x), float(fx.y))
                f.glUniform1f(uf["u_size"], float(fx.size * sc))
                f.glUniform1f(uf["u_rot"], float(fx.rot))
                f.glUniform1f(uf["u_alpha"], float(alpha))
                f.glDrawArrays(GL_TRIANGLES, 0, 6)
            self._fx_vao.release()
            self._fx_prog.release()

    # ---- animation & cursor gaze ----

    def _tick(self) -> None:
        if self.isVisible():
            self._update_cursor_gaze()
            self.rig.step(1.0 / 60.0)
            self.update()

    def _update_cursor_gaze(self) -> None:
        gpos = QCursor.pos()
        scale, ox, oy = self._viewport_transform()
        face_local = QPoint(round(ox + FACE[0] * scale), round(oy + FACE[1] * scale))
        face_global = self.mapToGlobal(face_local)
        dx = (gpos.x() - face_global.x()) / 680.0
        dy = (gpos.y() - face_global.y()) / 560.0
        self.rig.gaze_x = math.tanh(dx) * 0.78
        self.rig.gaze_y = math.tanh(dy) * 0.62

    # ---- mouse interaction ----

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._hovered = True
        self.hover_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._hovered = False
        self.hover_changed.emit(False)
        self.unsetCursor()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return

        ix, iy = self._widget_to_image(event.position())
        zone = self.rig.hit_test(ix, iy, self._alpha_map)
        if zone is None:
            event.ignore()
            return

        self._press_zone = zone
        self._press_global = event.globalPosition().toPoint()
        self._last_global = self._press_global
        self._press_img = (ix, iy)
        self._last_img = (ix, iy)
        self._max_pull_dist = 0.0

        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self._mode = "window_drag"
            self.window_drag_started.emit(self._press_global)
        else:
            self._mode = "click"
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        ix, iy = self._widget_to_image(event.position())

        if not (event.buttons() & Qt.MouseButton.LeftButton) or self._press_zone is None:
            zone = self.rig.hit_test(ix, iy, self._alpha_map)
            if zone in ("head", "hair_l", "hair_r", "coat_l", "coat_r"):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            elif zone in ("face", "ribbon", "skirt", "body"):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
            return

        gpos = event.globalPosition().toPoint()
        assert self._press_global is not None and self._last_global is not None
        moved_px = (gpos - self._press_global).manhattanLength()
        dx_global = gpos.x() - self._last_global.x()
        dy_global = gpos.y() - self._last_global.y()
        dx_img = ix - self._last_img[0]
        self._last_global = gpos
        self._last_img = (ix, iy)

        if self._mode == "click" and moved_px >= 7:
            if self._press_zone == "head":
                self._mode = "rub"
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            elif self._press_zone in ("hair_l", "hair_r", "coat_l", "coat_r"):
                self._mode = "pull"
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                self._mode = "window_drag"
                self.setCursor(Qt.CursorShape.SizeAllCursor)
                self.window_drag_started.emit(self._press_global)

        if self._mode == "rub":
            outcome = self.reactions.on_head_rub(self.rig, ix, iy, dx_img)
            if outcome and outcome.line:
                self.reaction_triggered.emit(outcome.zone, outcome.line)
        elif self._mode == "pull":
            # Restrained pull cap (±46px) so twin-tails and coat hems bend smoothly without tearing
            pull_x = max(-46.0, min(46.0, (ix - self._press_img[0]) * 0.55))
            pull_y = max(-36.0, min(36.0, (iy - self._press_img[1]) * 0.55))
            self._max_pull_dist = max(self._max_pull_dist, math.hypot(ix - self._press_img[0], iy - self._press_img[1]))
            if self._press_zone == "hair_l":
                self.rig.hair_l_drag_x.target = pull_x
                self.rig.hair_l_drag_y.target = pull_y
                self.rig.hair_l.target = max(-0.14, min(0.14, -pull_x * 0.0020))
            elif self._press_zone == "hair_r":
                self.rig.hair_r_drag_x.target = pull_x
                self.rig.hair_r_drag_y.target = pull_y
                self.rig.hair_r.target = max(-0.14, min(0.14, -pull_x * 0.0020))
            elif self._press_zone == "coat_l":
                self.rig.coat_l_pull_x.target = pull_x
                self.rig.coat_l_pull_y.target = pull_y
            elif self._press_zone == "coat_r":
                self.rig.coat_r_pull_x.target = pull_x
                self.rig.coat_r_pull_y.target = pull_y
        elif self._mode == "window_drag":
            self.rig.add_carry_inertia(float(dx_global), float(dy_global))
            self.window_drag_moved.emit(gpos, dx_global, dy_global)

        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._press_zone is None:
            event.ignore()
            return

        zone = self._press_zone
        mode = self._mode
        ix, iy = self._widget_to_image(event.position())

        self.rig.hair_l_drag_x.target = 0.0
        self.rig.hair_l_drag_y.target = 0.0
        self.rig.hair_r_drag_x.target = 0.0
        self.rig.hair_r_drag_y.target = 0.0
        self.rig.coat_l_pull_x.target = 0.0
        self.rig.coat_l_pull_y.target = 0.0
        self.rig.coat_r_pull_x.target = 0.0
        self.rig.coat_r_pull_y.target = 0.0

        self._press_zone = None
        self._press_global = None
        self._last_global = None
        self._mode = "none"
        self.unsetCursor()

        if mode == "click":
            outcome = self.reactions.on_zone_click(self.rig, zone, ix, iy)
            if outcome.line:
                self.reaction_triggered.emit(outcome.zone, outcome.line)
        elif mode == "pull":
            outcome = self.reactions.on_pull_release(self.rig, zone, self._max_pull_dist)
            if outcome and outcome.line:
                self.reaction_triggered.emit(outcome.zone, outcome.line)
        elif mode == "window_drag":
            self.rig.trigger_landing()
            self.window_drag_ended.emit()

        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        event.ignore()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)
