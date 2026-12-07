"""Product analytics API. Every response is computed from core/analytics tables."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics import activity, cohorts, features, funnels, overview, revenue, segmentation
from app.analytics.common import Filters, clean, data_bounds
from app.api.deps import cache, get_conn, get_filters

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.get("/meta", summary="Data bounds and available filter values")
def meta(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    lo, hi = data_bounds(conn)
    dims = {}
    for key, col in (("channel", "acquisition_channel"), ("campaign", "campaign"), ("segment", "customer_segment"),
                     ("region", "region"), ("device", "device_type")):
        dims[key] = [r[0] for r in conn.execute(text(f"SELECT {col}, count(*) FROM core.users GROUP BY 1 ORDER BY 2 DESC"))]
    events = [r[0] for r in conn.execute(text("SELECT event_name FROM core.events GROUP BY 1 ORDER BY count(*) DESC"))]
    feats = [r[0] for r in conn.execute(text("SELECT feature_name FROM core.events WHERE event_name = 'feature_used'"
                                              " GROUP BY 1 ORDER BY count(*) DESC"))]
    return clean({"data_start": lo, "data_end": hi, "dimensions": dims, "event_names": events, "features": feats})


@router.get("/overview")
def get_overview(f: Filters = Depends(get_filters), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "overview", f.model_dump(), lambda: overview.overview(conn, f))


@router.get("/activity")
def get_activity(f: Filters = Depends(get_filters), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "activity", f.model_dump(), lambda: activity.activity(conn, f))


@router.post("/funnel")
def post_funnel(req: funnels.FunnelRequest, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "funnel", req.model_dump(), lambda: funnels.run_funnel(conn, req))


@router.get("/funnel/default")
def default_funnel() -> dict[str, Any]:
    return {"steps": [s.model_dump() for s in funnels.DEFAULT_FUNNEL], "window_days": 7}


@router.post("/cohorts")
def post_cohorts(req: cohorts.CohortRequest, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "cohorts", req.model_dump(), lambda: cohorts.retention(conn, req))


@router.get("/segments/rfm")
def get_rfm(f: Filters = Depends(get_filters), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "rfm", f.model_dump(), lambda: segmentation.rfm(conn, f))


@router.get("/segments/engagement")
def get_engagement(f: Filters = Depends(get_filters), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "engagement", f.model_dump(), lambda: segmentation.engagement_and_lifecycle(conn, f))


@router.get("/segments/kmeans")
def get_kmeans(f: Filters = Depends(get_filters), k_min: int = Query(2, ge=2, le=10), k_max: int = Query(8, ge=2, le=12),
               conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    args = {**f.model_dump(), "k_min": k_min, "k_max": max(k_min, k_max)}
    return cache.get_or_compute(conn, "kmeans", args, lambda: segmentation.kmeans_segments(conn, f, k_min, max(k_min, k_max)))


@router.get("/revenue")
def get_revenue(f: Filters = Depends(get_filters), ltv_days: int = Query(90, ge=30, le=365),
                conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "revenue", {**f.model_dump(), "ltv": ltv_days}, lambda: revenue.revenue(conn, f, ltv_days))


@router.get("/campaigns")
def get_campaigns(f: Filters = Depends(get_filters), value_days: int = Query(90, ge=14, le=180),
                  conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "campaigns", {**f.model_dump(), "v": value_days},
                                lambda: revenue.campaigns(conn, f, value_days))


@router.get("/features")
def get_features(f: Filters = Depends(get_filters),
                 breakdown: Literal["channel", "segment", "device", "region"] = "segment",
                 conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "features", {**f.model_dump(), "b": breakdown},
                                lambda: features.feature_adoption(conn, f, breakdown))


@router.get("/features/retention")
def get_feature_retention(f: Filters = Depends(get_filters), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "feature_retention", f.model_dump(), lambda: features.adoption_vs_retention(conn, f))
