from __future__ import annotations

import datetime
import random
import time
from dataclasses import dataclass

from app.ui.live2d.rig import ShinkuRigState


@dataclass(frozen=True)
class ReactionOutcome:
    """Result of a tactile click/rub/pull interaction on Shinku."""

    zone: str
    line: str | None
    expression: str


# LLM emotion labels (character/character.json) -> (live2d_expr, fx_kind, hop_impulse)
# 1:1 exact match to all 10 official character/portraits/ emotion folders!
EMOTION_TO_LIVE2D: dict[str, tuple[str, str | None, float]] = {
    "平静": ("calm", None, 0.0),
    "开心": ("happy", "hikari", 0.08),
    "害羞": ("shy", "heart", 0.03),
    "傲娇": ("pout", "puff", 0.04),
    "生气": ("angry", "exclaim", 0.055),
    "伤心": ("sad", "feather", 0.0),
    "大哭": ("cry", "tear", 0.04),
    "委屈": ("aggrieved", "tear", 0.0),
    "惊讶": ("surprised", "exclaim", 0.085),
    "无语": ("speechless", "puff", 0.0),
}

# ---- 严格贴合 character/card.md 的二阶堂真红原设台词（纯第一人称「我」，称呼「悠马」） ----

_HEAD_PAT_LINES = (
    "……嗯。只在两个人独处的时候，我就当被悠马宠着的小孩子吧。",
    "别把蓝送我的红发带弄乱了哦，悠马。",
    "诶嘿嘿……被悠马这样摸头，感觉很安心呢。",
    "明明我才是姐姐啊……不过，再摸一会儿也行哦。",
    "能和悠马像这样平平稳稳地待在一起，我已经别无所求了。",
)

_HEAD_PAT_LATE_LINES = (
    "过了九点我本来就容易犯困……再这么摸下去，真的要睡着了哦。",
    "嗯……个子小体力少，晚上被这样轻摸着，眼皮都在打架了啦。",
)

_HEAD_PAT_MORNING_LINES = (
    "嗯……早上的低血压还没缓过来呢，再让我靠一会儿吧，悠马。",
    "早上好，悠马。……昨晚睡得好吗？",
)

_FACE_POKE_SOFT_LINES = (
    "别、别老是戳我的脸啦，多不好意思啊。",
    "喂，悠马……怎么突然戳我？",
    "悠马……我、我是不是稍微可爱了一点？",
    "在这个世界上，会说我可爱的，就只有悠马你一个啊。",
    "别一直盯着我看啦，我会害羞的哦？",
)

_FACE_POKE_POUT_LINES = (
    "算了，悠马大笨蛋，不理你了。",
    "……悠马你是笨蛋，变态，萝莉控。",
    "再这样捉弄我的话，我真的要生气了哦？",
    "真是拿你没办法，悠马怎么不管过多久都像个小孩子一样。",
)

_HAIR_TAP_LINES = (
    "喂，别乱碰头发啊，这两条红色发带是蓝送我的。",
    "弄散了的话，悠马你可要负责帮我重新扎好哦。",
    "嗯？发带歪了吗？……那帮我理一下吧，悠马。",
    "蓝以前还教过我，系上红发带会更可爱一点……是这样吗？",
)

_HAIR_PULL_LINES = (
    "不行，不许扯头发！蓝送我的发带都要掉了啦。",
    "喂，悠马！再拽双马尾我可真要生气了哦！",
    "……悠马大笨蛋。头发都被你拉疼了啊。",
)

_RIBBON_LINES = (
    "别、别老是盯着那里看啦，多不好意思啊。",
    "……果然我的胸部和身板还是这么小，一点女孩子的魅力都没有。",
    "……悠马你是笨蛋，变态，萝莉控。",
    "你什么时候变成这么随便的小朋友了，我可没这么养你啊。",
)

_COAT_LINES = (
    "这件白色研究长褂对我来说本来就有点大嘛，别老拽下摆啦。",
    "风津之滨的风吹过来的时候，衣摆就会像这样轻飘飘的。",
    "……怎么了？这件研究长褂还留着以前做研究时的回忆呢。",
    "现在已经是不会再降落羽毛的新世界了，不用担心哦，悠马。",
)

_SKIRT_LINES = (
    "不行的哦，悠马！那种事我是绝对不会允许的！",
    "……悠马你是笨蛋，变态，萝莉控。",
    "悠马你摆个臭脸也没用的，不行就是不行。",
    "要是再这么捉弄我，我真的会哭出来的哦……",
)

# (line, expr, fx_primary, fx_secondary) — 每句台词精准匹配对应人设意象粒子
_BODY_EVENTS: tuple[tuple[str, str, str, str | None], ...] = (
    ("停、停下……明明知道我怕痒！再挠我一辈子都不跟你说话了。", "surprised", "puff", "exclaim"),
    ("饿了吗，悠马？要不要吃烤蛋糕？什么都不加也一样美味哦。", "happy", "pancake", "hikari"),
    ("悠马，我觉得好好休息也是工作的一环哦。喝杯黑咖啡吧。", "calm", "coffee", None),
    ("咖啡的苦涩能让烤蛋糕更香甜，轮流吃才是最棒的哦。", "happy", "pancake", "coffee"),
    ("在悲伤的时候就牵起手来。牵着手，心就能连在一起哦。", "calm", "hikari", "feather"),
    ("呐，悠马。别光顾着发牢骚了，稍微动动手吧。", "speechless", "coffee", None),
    ("虽然我煎荷包蛋总会变成炒鸡蛋……但烤蛋糕我绝不会输给任何人。", "aggrieved", "pancake", None),
    ("所谓活着，就是亲手书写属于自己的故事。今天也要加油哦，悠马。", "calm", "feather", "hikari"),
)

_BODY_LATE_EVENT = (
    "熬夜可是健全思考能力的大敌。该睡的时候就什么都别想，好好去睡吧。",
    "calm",
    "zzz",
    "feather",
)


class ShinkuReactionController:
    """Tracks click/rub streaks and applies canon-faithful Nikaidou Shinku reactions & FX."""

    def __init__(self) -> None:
        self._last_zone: str = ""
        self._last_time: float = 0.0
        self._streak: int = 0
        self._last_line: str = ""
        self._last_rub_fx_time: float = 0.0
        self._last_rub_line_time: float = 0.0

    def _pick_line(self, pool: tuple[str, ...]) -> str:
        choices = [s for s in pool if s != self._last_line] or list(pool)
        line = random.choice(choices)
        self._last_line = line
        return line

    def _bump_streak(self, zone: str) -> int:
        now = time.monotonic()
        if zone == self._last_zone and (now - self._last_time) < 4.5:
            self._streak += 1
        else:
            self._streak = 1
            self._last_zone = zone
        self._last_time = now
        return self._streak

    def apply_llm_emotion(self, rig: ShinkuRigState, emotion: str | None) -> None:
        """Sync LLM reply emotion to Live2D expression, soft motion, and cohesive galgame FX."""
        expr, fx, hop = EMOTION_TO_LIVE2D.get((emotion or "").strip(), ("calm", None, 0.0))
        rig.set_expression(expr, hold_seconds=8.0 if expr != "calm" else 0.0)
        if hop > 0.0:
            rig.hop.impulse(hop)
            rig.squash.impulse(-hop * 0.9)
        if expr == "shy":
            rig.roll.impulse(random.choice((-0.18, 0.18)))
        elif expr == "pout":
            rig.angle_x.impulse(random.choice((-0.85, 0.85)))
            rig.hair_l.impulse(-0.18)
            rig.hair_r.impulse(0.18)
        elif expr == "sad":
            rig.angle_y.impulse(0.45)
        if fx == "tear":
            rig.spawn_fx("tear", 376.0, 145.0, count=1, spread_x=10.0, spread_y=6.0, size=36.0)
        elif fx == "feather":
            rig.spawn_fx("feather", random.choice((200.0, 470.0)), 95.0, count=2, spread_x=55.0, spread_y=25.0, size=56.0)
        elif fx == "hikari":
            rig.spawn_fx("hikari", 420.0, 110.0, count=2, spread_x=65.0, spread_y=28.0, size=58.0)
        elif fx is not None:
            rig.spawn_fx(fx, 425.0, 102.0, count=1, spread_x=22.0, spread_y=16.0, size=48.0)

    def on_zone_click(self, rig: ShinkuRigState, zone: str, img_x: float, img_y: float) -> ReactionOutcome:
        rig.wake_up()
        streak = self._bump_streak(zone)
        hour = datetime.datetime.now().hour

        if zone == "head":
            rig.squash.impulse(-0.18)
            rig.roll.impulse(random.choice((-0.18, 0.18)))
            rig.hair_l.impulse(0.16)
            rig.hair_r.impulse(-0.16)
            expr = "happy" if streak >= 2 or random.random() < 0.72 else "shy"
            rig.set_expression(expr, hold_seconds=4.5)
            rig.spawn_fx("hikari", img_x, max(60.0, img_y - 12.0), count=2, spread_x=78.0, spread_y=24.0, size=56.0)
            rig.spawn_fx("heart", 425.0 if random.random() < 0.5 else 245.0, 82.0, count=1, spread_x=26.0, spread_y=14.0, size=44.0)
            if (hour >= 21 or hour < 5) and random.random() < 0.45:
                rig.spawn_fx("zzz", 425.0, 88.0, count=1, spread_x=16.0, spread_y=10.0, size=46.0)
                return ReactionOutcome(zone, self._pick_line(_HEAD_PAT_LATE_LINES), expr)
            if 6 <= hour < 10 and random.random() < 0.35:
                return ReactionOutcome(zone, self._pick_line(_HEAD_PAT_MORNING_LINES), expr)
            return ReactionOutcome(zone, self._pick_line(_HEAD_PAT_LINES), expr)

        if zone == "face":
            dx = max(-9.0, min(9.0, (332.0 - img_x) * 0.20))
            dy = max(-5.0, min(6.0, (145.0 - img_y) * 0.12 + 2.5))
            rig.add_poke(img_x, img_y, dx, dy, radius=40.0)
            rig.angle_x.impulse(-dx * 0.08)
            rig.roll.impulse((img_x - 332.0) * 0.004)
            rig.squash.impulse(-0.08)
            fx_x = 235.0 if img_x < 332.0 else 430.0
            if streak >= 3:
                expr = "pout"
                rig.set_expression(expr, hold_seconds=4.8)
                rig.spawn_fx("puff", 426.0, 94.0, count=1, spread_x=14.0, spread_y=10.0, size=56.0)
                rig.spawn_fx("exclaim", 242.0, 96.0, count=1, spread_x=10.0, spread_y=10.0, size=44.0)
                return ReactionOutcome(zone, self._pick_line(_FACE_POKE_POUT_LINES), expr)
            expr = "surprised" if streak == 1 else "shy"
            rig.set_expression(expr, hold_seconds=4.0)
            rig.spawn_fx("hikari" if streak == 1 else "heart", fx_x, 96.0, count=1, spread_x=22.0, spread_y=16.0, size=48.0)
            return ReactionOutcome(zone, self._pick_line(_FACE_POKE_SOFT_LINES), expr)

        if zone in ("hair_l", "hair_r"):
            sign = -1.0 if zone == "hair_l" else 1.0
            if zone == "hair_l":
                rig.hair_l.impulse(sign * 0.55)
                rig.hair_l_drag_x.impulse(sign * 40.0)
            else:
                rig.hair_r.impulse(sign * 0.55)
                rig.hair_r_drag_x.impulse(sign * 40.0)
            rig.roll.impulse(-sign * 0.16)
            rig.hop.impulse(0.05)
            expr = "pout" if streak >= 2 else "surprised"
            rig.set_expression(expr, hold_seconds=4.2)
            rig.spawn_fx("ribbon", img_x, max(78.0, img_y - 12.0), count=1, spread_x=24.0, spread_y=16.0, size=52.0)
            rig.spawn_fx("puff" if streak >= 2 else "petal", img_x, img_y + 10.0, count=1, spread_x=32.0, spread_y=20.0, size=48.0)
            return ReactionOutcome(zone, self._pick_line(_HAIR_TAP_LINES), expr)

        if zone == "ribbon":
            rig.hop.impulse(0.065)
            rig.squash.impulse(-0.10)
            rig.coat_l.impulse(-0.16)
            rig.coat_r.impulse(0.16)
            line = self._pick_line(_RIBBON_LINES)
            if "胸部" in line or "身板" in line:
                expr = "aggrieved"
                rig.set_expression(expr, hold_seconds=4.4)
                rig.spawn_fx("tear", 376.0, 145.0, count=1, spread_x=8.0, spread_y=6.0, size=34.0)
            elif "变态" in line or "随便" in line:
                expr = "angry" if streak >= 2 else "pout"
                rig.set_expression(expr, hold_seconds=4.4)
                rig.spawn_fx("puff", 425.0, 98.0, count=1, spread_x=16.0, spread_y=12.0, size=54.0)
            else:
                expr = "shy"
                rig.set_expression(expr, hold_seconds=4.2)
                rig.spawn_fx("heart", 425.0, 108.0, count=1, spread_x=20.0, spread_y=14.0, size=44.0)
            return ReactionOutcome(zone, line, expr)

        if zone in ("coat_l", "coat_r"):
            sign = -1.0 if zone == "coat_l" else 1.0
            if zone == "coat_l":
                rig.coat_l.impulse(sign * 0.48)
                rig.coat_l_pull_x.impulse(sign * 34.0)
            else:
                rig.coat_r.impulse(sign * 0.48)
                rig.coat_r_pull_x.impulse(sign * 34.0)
            rig.skirt.impulse(sign * 0.20)
            expr = "calm" if streak == 1 else "surprised"
            rig.set_expression(expr, hold_seconds=3.8)
            # Signature Irotoridori no Sekai drifting white feathers + wind petals!
            rig.spawn_fx("feather", img_x, max(120.0, img_y - 160.0), count=2, spread_x=72.0, spread_y=50.0, size=58.0)
            rig.spawn_fx("petal", img_x, max(160.0, img_y - 100.0), count=1, spread_x=56.0, spread_y=40.0, size=48.0)
            return ReactionOutcome(zone, self._pick_line(_COAT_LINES), expr)

        if zone == "skirt":
            rig.hop.impulse(0.10)
            rig.squash.impulse(-0.13)
            rig.skirt.impulse(random.choice((-0.42, 0.42)))
            rig.coat_l.impulse(-0.28)
            rig.coat_r.impulse(0.28)
            line = self._pick_line(_SKIRT_LINES)
            if "哭出来" in line:
                expr = "cry"
                rig.set_expression(expr, hold_seconds=4.6)
                rig.spawn_fx("tear", 376.0, 145.0, count=2, spread_x=18.0, spread_y=8.0, size=36.0)
            else:
                expr = "angry" if streak >= 2 else "pout"
                rig.set_expression(expr, hold_seconds=4.6)
                rig.spawn_fx("exclaim", 428.0, 96.0, count=1, spread_x=14.0, spread_y=12.0, size=46.0)
                rig.spawn_fx("puff", 242.0, 106.0, count=1, spread_x=16.0, spread_y=12.0, size=52.0)
            return ReactionOutcome(zone, line, expr)

        # body: canon mix of ticklishness, hotcakes, black coffee, hand-holding, and bedtime reminder
        rig.hop.impulse(0.05)
        rig.squash.impulse(-0.07)
        if (hour >= 21 or hour < 5) and random.random() < 0.35:
            line, expr, fx1, fx2 = _BODY_LATE_EVENT
        else:
            candidates = [ev for ev in _BODY_EVENTS if ev[0] != self._last_line] or list(_BODY_EVENTS)
            line, expr, fx1, fx2 = random.choice(candidates)
        self._last_line = line
        rig.set_expression(expr, hold_seconds=4.2)
        fx_x = 465.0 if img_x >= 330.0 else 205.0
        fx_y = 140.0 if fx1 in ("feather", "zzz") else 245.0
        rig.spawn_fx(fx1, fx_x, fx_y, count=1, spread_x=28.0, spread_y=18.0, size=56.0)
        if fx2 is not None:
            rig.spawn_fx(fx2, 660.0 - fx_x, fx_y - 30.0, count=1, spread_x=28.0, spread_y=18.0, size=48.0)
        return ReactionOutcome("body", line, expr)

    def on_head_rub(self, rig: ShinkuRigState, img_x: float, img_y: float, dx_img: float) -> ReactionOutcome | None:
        """Gentle, cozy continuous head patting with warm dawn light motes & soft hearts."""
        rig.wake_up()
        rig.squash.target = -0.018
        rig.roll.impulse(max(-0.08, min(0.08, dx_img * 0.004)))
        rig.hair_l.impulse(dx_img * 0.004)
        rig.hair_r.impulse(dx_img * 0.004)
        rig.set_expression("happy", hold_seconds=2.8)

        now = time.monotonic()
        if now - self._last_rub_fx_time > 0.65:
            self._last_rub_fx_time = now
            kind = "hikari" if random.random() < 0.55 else "heart"
            side_x = random.choice((245.0, 425.0))
            rig.spawn_fx(kind, side_x, 86.0, count=1, spread_x=28.0, spread_y=16.0, size=46.0)

        if now - self._last_rub_line_time > 4.4:
            self._last_rub_line_time = now
            return ReactionOutcome("head", self._pick_line(_HEAD_PAT_LINES), "happy")
        return None

    def on_pull_release(self, rig: ShinkuRigState, zone: str, pull_dist: float) -> ReactionOutcome | None:
        if pull_dist < 22.0:
            return None
        rig.wake_up()
        if zone in ("hair_l", "hair_r"):
            rig.set_expression("pout", hold_seconds=4.5)
            side_x = 435.0 if zone == "hair_r" else 235.0
            rig.spawn_fx("ribbon", side_x, 125.0, count=1, spread_x=18.0, spread_y=14.0, size=52.0)
            rig.spawn_fx("puff", side_x, 90.0, count=1, spread_x=16.0, spread_y=12.0, size=54.0)
            return ReactionOutcome(zone, self._pick_line(_HAIR_PULL_LINES), "pout")
        if zone in ("coat_l", "coat_r"):
            rig.set_expression("surprised", hold_seconds=3.8)
            fx_x = 165.0 if zone == "coat_l" else 565.0
            rig.spawn_fx("feather", fx_x, 380.0, count=2, spread_x=55.0, spread_y=45.0, size=58.0)
            rig.spawn_fx("petal", fx_x, 440.0, count=1, spread_x=45.0, spread_y=35.0, size=48.0)
            return ReactionOutcome(zone, self._pick_line(_COAT_LINES), "surprised")
        return None
