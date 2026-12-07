"""Reproducible synthetic event generator for "Lumen Market", a fictional
e-commerce marketplace with an optional paid membership (plus / premium).

Behaviour is driven by latent per-user parameters whose true values are known,
so analytical and statistical outputs can be checked against ground truth:

* engagement rate λ  — gamma distributed, scaled by channel, segment, device
* churn hazard       — constant daily hazard that falls with λ, plus "one and done" users
* feature adoption   — adoption probability rises steeply with λ (a confounder);
                       the *causal* effect of adopting wishlist on churn hazard is ×0.90
* purchase funnel    — per-session probabilities for search → view → cart → checkout → purchase
* experiments        — four embedded experiments with known true effects, assigned with
                       the platform's own deterministic hash (app.experiments.assignment)

Instrumentation is deliberately imperfect: client retries (same event_id),
double-fired events (new event_id, same content), late mobile uploads, missing
and inconsistently-cased context, naive timestamps, legacy v1 purchase events,
PII that clients should not send, malformed events, missing signup events, and a
three-day add_to_cart tracking outage on desktop web.
"""
from __future__ import annotations

import math
import random
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterator

import numpy as np

from app.experiments.assignment import VariantSpec, assign
from app.pipeline.reference import FX_TO_USD

UTC = timezone.utc
DAY = 86400.0

CHANNELS = {  # share, engagement mult, purchase mult, one-and-done prob
    "organic_search": (0.27, 1.00, 1.00, 0.30),
    "paid_search":    (0.18, 0.90, 1.10, 0.35),
    "social":         (0.16, 0.70, 0.70, 0.45),
    "email":          (0.10, 1.25, 1.30, 0.20),
    "referral":       (0.08, 1.30, 1.20, 0.20),
    "affiliate":      (0.09, 0.75, 0.90, 0.45),
    "direct":         (0.12, 1.10, 1.10, 0.25),
}
CAMPAIGNS = {
    "paid_search": ["brand_search", "generic_search"],
    "social": ["spring_promo", "influencer_q2", "retargeting"],
    "email": ["newsletter", "winback"],
    "affiliate": ["coupon_sites", "review_blogs"],
}
SEGMENTS = {  # share, engagement mult, order value mult, purchase mult
    "consumer": (0.75, 1.00, 1.0, 1.0),
    "small_business": (0.20, 1.15, 2.2, 1.2),
    "enterprise": (0.05, 1.30, 4.0, 1.3),
}
REGIONS = {  # share, currencies, raw spellings clients send
    "north_america": (0.40, ["USD"], ["north_america", "NA", "US", "us"]),
    "europe": (0.30, ["EUR", "EUR", "GBP"], ["europe", "EU", "de", "UK"]),
    "asia_pacific": (0.20, ["INR", "USD"], ["asia_pacific", "APAC", "IN", "au"]),
    "latin_america": (0.10, ["USD"], ["latin_america", "LATAM", "br"]),
}
DEVICES = {  # share, conversion mult, raw spellings
    "desktop": (0.45, 1.00, ["desktop", "Desktop", "web", "windows"]),
    "mobile": (0.45, 0.80, ["mobile", "iOS", "android", "Mobile"]),
    "tablet": (0.10, 0.90, ["tablet", "iPad"]),
}
CATEGORIES = ["electronics", "home", "fashion", "beauty", "sports", "books", "toys", "garden"]
SEARCH_TERMS = ["wireless headphones", "desk lamp", "running shoes", "coffee grinder", "yoga mat",
                "phone case", "backpack", "board game", "face serum", "garden hose", "novel", "blender"]
FEATURES = {  # base adoption prob at λ=1, sensitivity to λ
    "wishlist": (0.35, 1.6),
    "price_alerts": (0.15, 1.8),
    "recommendations": (0.45, 1.0),
    "saved_search": (0.12, 1.5),
    "product_compare": (0.10, 1.2),
}
PLANS = {"plus": 9.99, "premium": 19.99}


@dataclass
class ExperimentTruth:
    experiment_id: str
    name: str
    hypothesis: str
    variants: list[tuple[str, float]]
    start: date
    end: date
    primary_metric: str
    secondary_metrics: list[str]
    guardrail_metrics: list[str]
    true_effect: str
    mde_relative: float = 0.05


DEFAULT_EXPERIMENTS = [
    ExperimentTruth(
        "checkout_redesign_v2", "Checkout redesign v2",
        "A single-page checkout increases the share of exposed users who complete a purchase.",
        [("control", 0.5), ("treatment", 0.5)], date(2026, 8, 1), date(2026, 9, 15),
        "purchase_conversion", ["revenue_per_user", "orders_per_user"], ["average_order_value", "subscription_cancellation_rate"],
        "treatment multiplies P(purchase | checkout_started) by 1.10; order value unchanged",
        mde_relative=0.08,
    ),
    ExperimentTruth(
        "recs_carousel", "Recommendations carousel on product pages",
        "Showing a 'similar items' carousel increases add-to-cart conversion.",
        [("control", 1 / 3), ("carousel_a", 1 / 3), ("carousel_b", 1 / 3)], date(2026, 7, 1), date(2026, 8, 15),
        "add_to_cart_conversion", ["purchase_conversion", "revenue_per_user"], ["sessions_per_user"],
        "carousel_a: no effect; carousel_b multiplies P(add_to_cart | session with product view) by 1.12",
        mde_relative=0.08,
    ),
    ExperimentTruth(
        "pricing_page_aa", "A/A test on the pricing page",
        "Calibration test: two identical experiences, no difference is expected.",
        [("control", 0.5), ("treatment", 0.5)], date(2026, 9, 1), date(2026, 10, 15),
        "purchase_conversion", ["revenue_per_user", "subscription_conversion"], ["sessions_per_user"],
        "none (A/A)",
        mde_relative=0.10,
    ),
    ExperimentTruth(
        "onboarding_tour", "Guided onboarding tour for new users",
        "A guided first-session tour increases early engagement of new signups.",
        [("control", 0.5), ("treatment", 0.5)], date(2026, 6, 1), date(2026, 7, 15),
        "active_days_per_user", ["purchase_conversion"], ["subscription_cancellation_rate"],
        "treatment multiplies engagement λ by 1.08; BUG: 30% of treatment exposures on mobile are never logged (sample ratio mismatch)",
        mde_relative=0.08,
    ),
]


@dataclass
class GeneratorConfig:
    n_users: int = 5000
    anonymous_visitor_ratio: float = 0.6   # extra anonymous-only visitors per signup
    start: date = date(2026, 3, 1)
    end: date = date(2026, 10, 31)         # last day of activity (inclusive)
    seed: int = 42
    # instrumentation imperfections
    retry_duplicate_rate: float = 0.010
    double_fire_rate: float = 0.004
    late_rate: float = 0.020
    missing_device_rate: float = 0.030
    missing_region_rate: float = 0.020
    naive_timestamp_rate: float = 0.010
    invalid_rate: float = 0.003
    pii_leak_rate: float = 0.010
    missing_signup_rate: float = 0.005
    legacy_purchase_share: float = 0.15
    outage_start: date = date(2026, 9, 20)
    outage_days: int = 3
    experiments: list[ExperimentTruth] = field(default_factory=lambda: list(DEFAULT_EXPERIMENTS))


@dataclass
class GeneratedEvent:
    payload: dict[str, Any]
    received_at: datetime


class _User:
    __slots__ = ("idx", "user_id", "anon_id", "channel", "campaign", "segment", "region", "currency",
                 "device", "lam", "purchase_mult", "value_mult", "signup_t", "end_t", "features",
                 "sub", "app_version", "exp_variants", "sessions", "region_raw", "device_raw")


def _pick(rng: random.Random, table: dict[str, tuple]) -> str:
    r, acc = rng.random(), 0.0
    for k, v in table.items():
        acc += v[0]
        if r < acc:
            return k
    return k


class EventGenerator:
    def __init__(self, cfg: GeneratorConfig):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.np_rng = np.random.default_rng(cfg.seed)
        self.t0 = datetime(cfg.start.year, cfg.start.month, cfg.start.day, tzinfo=UTC).timestamp()
        self.t_end = datetime(cfg.end.year, cfg.end.month, cfg.end.day, tzinfo=UTC).timestamp() + DAY
        self.n_days = int((self.t_end - self.t0) // DAY)
        self.exp = {e.experiment_id: e for e in cfg.experiments}
        self.exp_window = {
            e.experiment_id: (datetime(e.start.year, e.start.month, e.start.day, tzinfo=UTC).timestamp(),
                              datetime(e.end.year, e.end.month, e.end.day, tzinfo=UTC).timestamp() + DAY)
            for e in cfg.experiments
        }
        self.outage = (datetime(cfg.outage_start.year, cfg.outage_start.month, cfg.outage_start.day, tzinfo=UTC).timestamp(),
                       datetime(cfg.outage_start.year, cfg.outage_start.month, cfg.outage_start.day, tzinfo=UTC).timestamp()
                       + cfg.outage_days * DAY)
        self.stats: dict[str, int] = {k: 0 for k in (
            "emitted", "retry_duplicates", "double_fires", "late", "invalid", "pii_leaks", "missing_signup",
            "outage_dropped", "legacy_purchases", "exposure_logging_dropped")}
        self._order_seq = 0
        self._sub_seq = 0

    # ------------------------------------------------------------ helpers
    def _uuid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def _variant(self, exp_id: str, user_id: str, t: float) -> str | None:
        lo, hi = self.exp_window[exp_id]
        if not lo <= t < hi:
            return None
        e = self.exp[exp_id]
        a = assign(exp_id, user_id, [VariantSpec(k, w) for k, w in e.variants])
        return a.variant

    def _signup_time(self) -> float:
        # Signups grow ~60% over the window with a weekly cycle (fewer at weekends).
        while True:
            u = self.rng.random()
            day = int(self.n_days * (math.sqrt(1 + 3.2 * u) - 1) / (math.sqrt(4.2) - 1))
            day = min(day, self.n_days - 1)
            wd = datetime.fromtimestamp(self.t0 + day * DAY, UTC).weekday()
            if self.rng.random() < (0.8 if wd >= 5 else 1.0):
                return self.t0 + day * DAY + self._time_of_day()

    def _time_of_day(self) -> float:
        # Bimodal daily traffic: lunchtime and evening peaks (UTC for simplicity).
        hour = self.rng.gauss(13, 2.5) if self.rng.random() < 0.45 else self.rng.gauss(20, 2.0)
        return (hour % 24) * 3600 + self.rng.random() * 3600

    # ------------------------------------------------------------ emission
    def _emit(self, out: list[GeneratedEvent], user: _User | None, name: str, t: float, props: dict,
              session_id: str | None, anon_only: bool = False, version: int = 1, link_anon: bool = False) -> None:
        cfg, rng = self.cfg, self.rng
        if anon_only:
            device_raw, region_raw, app_version, user_id, anon = (
                user.device_raw, user.region_raw, user.app_version, None, user.anon_id)
        else:
            device_raw, region_raw, app_version, user_id, anon = (
                user.device_raw, user.region_raw, user.app_version, user.user_id, None)
        context: dict[str, Any] = {"os": "web" if user.device == "desktop" else ("ios" if "i" in device_raw.lower() else "android"),
                                   "app_version": app_version, "library": "lumen-sdk-ts/1.0"}
        if rng.random() >= cfg.missing_device_rate:
            context["device_type"] = device_raw
        if rng.random() >= cfg.missing_region_rate:
            context["region"] = region_raw
        dt = datetime.fromtimestamp(t, UTC)
        ts = dt.isoformat().replace("+00:00", "") if rng.random() < cfg.naive_timestamp_rate else dt.isoformat()
        payload: dict[str, Any] = {
            "event_id": self._uuid(), "event_name": name, "schema_version": version, "timestamp": ts,
            "session_id": session_id, "properties": props, "context": context,
        }
        if user_id:
            payload["user_id"] = user_id
        if anon or link_anon:
            payload["anonymous_id"] = user.anon_id

        if rng.random() < cfg.invalid_rate:
            self._corrupt(payload)
            self.stats["invalid"] += 1

        lag = rng.lognormvariate(0.5, 0.8)                  # normal path: a few seconds
        if rng.random() < cfg.late_rate:                     # offline mobile upload
            lag = rng.uniform(6 * 3600, 5 * DAY)
            self.stats["late"] += 1
        received = datetime.fromtimestamp(t + lag, UTC)
        out.append(GeneratedEvent(payload, received))
        self.stats["emitted"] += 1

        if rng.random() < cfg.retry_duplicate_rate:        # network retry, same event_id
            out.append(GeneratedEvent(dict(payload), received + timedelta(seconds=rng.uniform(1, 30))))
            self.stats["retry_duplicates"] += 1
        if rng.random() < cfg.double_fire_rate:            # handler fired twice, new event_id
            dup = dict(payload, event_id=self._uuid())
            out.append(GeneratedEvent(dup, received + timedelta(milliseconds=rng.uniform(5, 400))))
            self.stats["double_fires"] += 1

    def _corrupt(self, p: dict) -> None:
        kind = self.rng.randrange(6)
        if kind == 0 and p["properties"]:
            p["properties"] = dict(p["properties"])
            p["properties"].pop(next(iter(p["properties"])))         # missing required property
        elif kind == 1:
            p["timestamp"] = (datetime.fromisoformat(p["timestamp"]).replace(tzinfo=UTC) + timedelta(days=3)).isoformat()  # clock skew
        elif kind == 2:
            p["event_name"] = p["event_name"] + "d"                  # typo'd event name
        elif kind == 3:
            p.pop("user_id", None); p.pop("anonymous_id", None)      # lost identity
        elif kind == 4 and p["properties"]:
            k = next(iter(p["properties"]))
            p["properties"] = dict(p["properties"], **{k: {"nested": True}})  # wrong type
        else:
            p["event_id"] = "not-a-uuid"

    # ------------------------------------------------------------ users
    def _make_user(self, idx: int) -> _User:
        rng, cfg = self.rng, self.cfg
        u = _User()
        u.idx = idx
        u.user_id = f"u_{idx:07d}"
        u.anon_id = f"a_{self._uuid()[:18]}"
        u.channel = _pick(rng, CHANNELS)
        u.campaign = rng.choice(CAMPAIGNS[u.channel]) if u.channel in CAMPAIGNS else "none"
        u.segment = _pick(rng, SEGMENTS)
        u.region = _pick(rng, REGIONS)
        u.currency = rng.choice(REGIONS[u.region][1])
        u.region_raw = rng.choice(REGIONS[u.region][2])
        u.device = _pick(rng, DEVICES)
        u.device_raw = rng.choice(DEVICES[u.device][2])
        ch, seg, dev = CHANNELS[u.channel], SEGMENTS[u.segment], DEVICES[u.device]
        u.lam = rng.gammavariate(1.3, 1.0) * ch[1] * seg[1]
        u.purchase_mult = ch[2] * seg[3] * dev[1]
        u.value_mult = seg[2]
        u.signup_t = self._signup_time()
        u.app_version = rng.choice(["2.8.1", "2.9.0"]) if (u.device != "desktop" and rng.random() < 0.25) else rng.choice(["3.1.0", "3.2.0", "3.2.1"])
        u.exp_variants = {}
        u.sessions = 0
        u.features = {}
        u.sub = None
        # Onboarding tour experiment acts at signup: treatment raises engagement.
        v = self._variant("onboarding_tour", u.user_id, u.signup_t)
        if v is not None:
            u.exp_variants["onboarding_tour"] = v
            if v == "treatment":
                u.lam *= 1.08
        # Feature adoption is confounded with engagement.
        for f, (base, sens) in FEATURES.items():
            p = min(0.95, base * (u.lam ** sens))
            if rng.random() < p:
                u.features[f] = u.signup_t + rng.expovariate(1 / (14 * DAY / max(u.lam, 0.2)))
        # Lifetime: one-and-done users, otherwise exponential with hazard falling in λ.
        # Adopting wishlist causally reduces the hazard by 10% from the adoption time.
        if rng.random() < ch[3] / (0.6 + 0.4 * u.lam):
            u.end_t = u.signup_t + rng.uniform(0, 2 * DAY)
        else:
            h = 0.010 / (0.4 + u.lam)                       # per day
            e = rng.expovariate(1.0)
            t_w = u.features.get("wishlist")
            if t_w is not None and (t_w - u.signup_t) / DAY * h < e:
                e_before = (t_w - u.signup_t) / DAY * h
                life = (t_w - u.signup_t) / DAY + (e - e_before) / (0.9 * h)
            else:
                life = e / h
            u.end_t = u.signup_t + life * DAY
        u.end_t = min(u.end_t, self.t_end)
        # Membership: more likely for engaged users; cancellation hazard thereafter.
        if rng.random() < min(0.6, 0.06 * u.lam * seg[1]):
            start = u.signup_t + rng.expovariate(1 / (20 * DAY))
            if start < u.end_t:
                plan = "premium" if rng.random() < (0.25 + 0.3 * (u.segment != "consumer")) else "plus"
                period = "annual" if rng.random() < 0.2 else "monthly"
                cancel = start + rng.expovariate(1 / (150 * DAY))
                if cancel > u.end_t and rng.random() < 0.5:
                    cancel = u.end_t                        # churning users often cancel on the way out
                self._sub_seq += 1
                u.sub = {"id": f"sub_{self._sub_seq:07d}", "plan": plan, "period": period, "start": start,
                         "cancel": cancel if cancel < self.t_end else None}
        return u

    # ------------------------------------------------------------ sessions
    def _session(self, out: list[GeneratedEvent], u: _User, t: float, first: bool) -> None:
        rng = self.rng
        u.sessions += 1
        sid = f"s_{u.idx:07d}_{u.sessions:05d}"
        dev_conv = DEVICES[u.device][1]

        def step(mean: float = 35.0) -> float:
            return rng.expovariate(1 / mean) + 1.0

        if first:
            # Anonymous landing before signup, then identification.
            for page in ("landing", "pricing")[: 1 + (rng.random() < 0.4)]:
                self._emit(out, u, "page_viewed", t, {"page": f"/{page}", "page_type": page}, sid, anon_only=True)
                t += step()
            props = {"signup_method": rng.choice(["email", "email", "google", "apple"]),
                     "acquisition_channel": u.channel, "campaign": u.campaign, "customer_segment": u.segment}
            if rng.random() < self.cfg.pii_leak_rate:
                props["email"] = f"user{u.idx}@example.com"
                self.stats["pii_leaks"] += 1
            if rng.random() < self.cfg.missing_signup_rate:
                self.stats["missing_signup"] += 1
            else:
                self._emit(out, u, "user_signed_up", t, props, sid, link_anon=True)
            t += step()
            if "onboarding_tour" in u.exp_variants:
                v = u.exp_variants["onboarding_tour"]
                lost = v == "treatment" and u.device == "mobile" and rng.random() < 0.30
                if lost:
                    self.stats["exposure_logging_dropped"] += 1
                else:
                    self._emit(out, u, "experiment_exposure", t, {"experiment_id": "onboarding_tour", "variant": v}, sid)
                t += step()
        else:
            self._emit(out, u, "session_started", t, {"entry_page": "/", "is_first_session": False}, sid)
            t += step(5)
            if rng.random() < 0.3:
                self._emit(out, u, "login", t, {"method": "password"}, sid)
                t += step()

        # Pricing page A/A test: exposure on the pricing page, no behavioural change.
        if rng.random() < 0.25:
            self._emit(out, u, "page_viewed", t, {"page": "/pricing", "page_type": "pricing"}, sid)
            v = self._variant("pricing_page_aa", u.user_id, t)
            if v is not None:
                u.exp_variants.setdefault("pricing_page_aa", v)
                self._emit(out, u, "experiment_exposure", t + 0.5, {"experiment_id": "pricing_page_aa", "variant": v}, sid)
            t += step()

        for _ in range(1 + int(rng.random() < 0.6)):
            self._emit(out, u, "page_viewed", t, {"page": "/", "page_type": rng.choice(["home", "category"])}, sid)
            t += step()

        if rng.random() < 0.45:
            self._emit(out, u, "search_performed", t, {"query": rng.choice(SEARCH_TERMS), "results_count": rng.randint(0, 80)}, sid)
            t += step()

        # Product views; the recommendations carousel experiment is exposed on the first product page.
        n_views = 1 + min(12, int(rng.expovariate(1 / (1.5 + 0.8 * min(u.lam, 3)))))
        if rng.random() < 0.15:
            n_views = 0
        cart: list[tuple[str, str, float]] = []
        atc_mult = 1.0
        for i in range(n_views):
            cat = rng.choice(CATEGORIES)
            pid = f"p_{cat[:3]}_{rng.randint(1, 400):04d}"
            price = round(rng.lognormvariate(3.3, 0.7) * u.value_mult, 2)
            self._emit(out, u, "product_viewed", t, {"product_id": pid, "category": cat, "price": price, "list_position": i}, sid)
            t += step()
            if i == 0:
                v = self._variant("recs_carousel", u.user_id, t)
                if v is not None:
                    u.exp_variants.setdefault("recs_carousel", v)
                    self._emit(out, u, "experiment_exposure", t, {"experiment_id": "recs_carousel", "variant": v}, sid)
                    if v == "carousel_b":
                        atc_mult = 1.12
            if rng.random() < 0.10 * u.purchase_mult * atc_mult * (1.25 if u.sub else 1.0):
                cart.append((pid, cat, price))
                in_outage = self.outage[0] <= t < self.outage[1] and u.device == "desktop"
                if in_outage:
                    self.stats["outage_dropped"] += 1
                else:
                    self._emit(out, u, "add_to_cart", t, {"product_id": pid, "quantity": 1, "price": price, "category": cat}, sid)
                t += step()

        # Feature usage for adopted features.
        for f, t_adopt in u.features.items():
            if t >= t_adopt and rng.random() < 0.35:
                self._emit(out, u, "feature_used", t, {"feature_name": f, "action": "open"}, sid)
                t += step()

        if cart and rng.random() < 0.58:
            value = round(sum(c[2] for c in cart), 2)
            self._emit(out, u, "checkout_started", t, {"cart_value": value, "n_items": len(cart)}, sid)
            t += step(60)
            p_buy = min(0.97, 0.60 * dev_conv * (1.0 + 0.15 * (u.purchase_mult - 1)))
            v = self._variant("checkout_redesign_v2", u.user_id, t)
            if v is not None:
                u.exp_variants.setdefault("checkout_redesign_v2", v)
                self._emit(out, u, "experiment_exposure", t, {"experiment_id": "checkout_redesign_v2", "variant": v}, sid)
                if v == "treatment":
                    p_buy = min(0.97, p_buy * 1.10)
            if rng.random() < p_buy:
                self._order_seq += 1
                order_id = f"o_{self._order_seq:08d}"
                if u.app_version.startswith("2.") and rng.random() < 0.9:
                    self.stats["legacy_purchases"] += 1
                    self._emit(out, u, "purchase_completed", t, {"order_id": order_id, "amount": value}, sid, version=1)
                else:
                    local = round(value / FX_TO_USD[u.currency], 2)
                    self._emit(out, u, "purchase_completed", t, {
                        "order_id": order_id, "revenue": local, "currency": u.currency, "n_items": len(cart),
                        "payment_method": rng.choice(["card", "card", "paypal", "wallet"]),
                        "coupon_applied": rng.random() < 0.2}, sid, version=2)

    # ------------------------------------------------------------ main loop
    def _user_events(self, u: _User) -> list[GeneratedEvent]:
        out: list[GeneratedEvent] = []
        self._session(out, u, u.signup_t, first=True)
        start_day = int((u.signup_t - self.t0) // DAY) + 1
        end_day = int((u.end_t - self.t0) // DAY)
        if end_day >= start_day:
            days = np.arange(start_day, end_day + 1)
            weekday = (days + datetime.fromtimestamp(self.t0, UTC).weekday()) % 7
            weekend = np.where(weekday >= 5, 1.15 if u.segment == "consumer" else 0.6, 1.0)
            tenure = (days - start_day + 1)
            novelty = 1.0 + 0.8 * np.exp(-tenure / 7.0)            # early-life engagement boost
            month = np.array([datetime.fromtimestamp(self.t0 + d * DAY, UTC).month for d in days])
            season = np.where(month == 10, 1.15, 1.0)
            rate = 0.07 * u.lam * weekend * novelty * season
            counts = self.np_rng.poisson(np.minimum(rate, 3.0))
            for d, c in zip(days[counts > 0], counts[counts > 0]):
                for _ in range(int(c)):
                    n_before = len(out)
                    start = self.t0 + d * DAY + self._time_of_day()
                    self._session(out, u, start, first=False)
                    # end_day can be the day *after* cfg.end for users still active at the end (end_t == t_end is
                    # midnight). Sessions starting after the end are discarded rather than not generated, so the
                    # random stream — and therefore every other event — is unchanged.
                    if start >= self.t_end:
                        del out[n_before:]
        # Subscription lifecycle events attach to their own short sessions.
        if u.sub:
            s = u.sub
            u.sessions += 1
            sid = f"s_{u.idx:07d}_{u.sessions:05d}"
            price = PLANS[s["plan"]] * (10 if s["period"] == "annual" else 1)
            self._emit(out, u, "subscription_started", s["start"], {"subscription_id": s["id"], "plan": s["plan"],
                       "price": price, "billing_period": s["period"]}, sid)
            if s["cancel"] is not None:
                u.sessions += 1
                sid = f"s_{u.idx:07d}_{u.sessions:05d}"
                self._emit(out, u, "subscription_cancelled", s["cancel"], {"subscription_id": s["id"], "plan": s["plan"],
                           "reason": self.rng.choice(["price", "not_using", "switched", "other"])}, sid)
        return out

    def _anonymous_visitor(self, idx: int) -> list[GeneratedEvent]:
        u = self._make_user(10_000_000 + idx)   # reuse attribute draws; this visitor never signs up
        out: list[GeneratedEvent] = []
        t = u.signup_t
        for s in range(1 + int(self.rng.random() < 0.25)):
            if t >= self.t_end:
                break
            sid = f"s_anon_{idx:07d}_{s}"
            self._emit(out, u, "page_viewed", t, {"page": "/landing", "page_type": "landing"}, sid, anon_only=True)
            for _ in range(self.rng.randint(0, 3)):
                t += self.rng.expovariate(1 / 40) + 1
                cat = self.rng.choice(CATEGORIES)
                self._emit(out, u, "product_viewed", t, {"product_id": f"p_{cat[:3]}_{self.rng.randint(1, 400):04d}",
                           "category": cat, "price": 30.0}, sid, anon_only=True)
            t += self.rng.uniform(1, 10) * DAY
        return out

    def generate(self) -> Iterator[GeneratedEvent]:
        """Yield events user by user (not globally time-ordered, like real multi-client traffic)."""
        n_anon = int(self.cfg.n_users * self.cfg.anonymous_visitor_ratio)
        for i in range(self.cfg.n_users):
            u = self._make_user(i)
            yield from self._user_events(u)
            if i < n_anon:
                yield from self._anonymous_visitor(i)

    def truth(self) -> dict[str, Any]:
        return {
            "config": {k: (str(v) if isinstance(v, date) else v) for k, v in asdict(self.cfg).items() if k != "experiments"},
            "experiments": [dict(asdict(e), start=str(e.start), end=str(e.end)) for e in self.cfg.experiments],
            "causal_truths": {
                "wishlist_adoption": "reduces daily churn hazard by 10% (hazard × 0.90) from adoption onward; adoption probability ∝ λ^1.6, so naive adopter vs non-adopter comparisons overstate the effect",
                "other_features": "no causal effect on churn; any association with retention is confounding through λ",
            },
            "injected_faults": self.stats,
        }
