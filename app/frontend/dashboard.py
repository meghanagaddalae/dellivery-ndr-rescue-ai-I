"""Streamlit operations dashboard."""

import os
import sys
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

try:
    for key in ("OPERATIONS_API_KEY", "OPERATIONS_API_URL"):
        if key in st.secrets:
            os.environ[key] = str(st.secrets[key])
except (FileNotFoundError, AttributeError):
    pass

from app.config import get_settings
from app.frontend.operations_api import OperationsAPIClient, OperationsAPIError

settings = get_settings()

st.set_page_config(
    page_title="NDR Rescue Operations",
    page_icon="🚚",
    layout="wide",
)

st.markdown(
    """
    <style>
    .metric-card {background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:16px;}
    .stMetric {background:#f8fafc;border-radius:10px;padding:12px;}
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("Dellivery NDR Rescue")
st.caption("Operations console")

if (
    settings.operations_api_key is None
    or not settings.operations_api_key.get_secret_value().strip()
):
    st.error("Configure OPERATIONS_API_KEY for the dashboard server.")
    st.stop()

operations_api = OperationsAPIClient(
    settings.operations_api_url,
    settings.operations_api_key.get_secret_value(),
)

try:
    metrics = operations_api.get("/api/operations/metrics")
    shipments = operations_api.get("/api/operations/shipments")
except OperationsAPIError as exc:
    st.error(str(exc))
    st.stop()

metric_columns = st.columns(7)
metric_columns[0].metric("Total NDR", metrics["total_ndr_shipments"])
metric_columns[1].metric("Contacted", metrics["contacted_customers"])
metric_columns[2].metric("Resolved", metrics["resolved_conversations"])
metric_columns[3].metric("Rescued", metrics["rescued_shipments"])
metric_columns[4].metric("Rescue %", f"{metrics['rescue_percentage']:.1f}")
metric_columns[5].metric("Pending", metrics["pending_conversations"])
metric_columns[6].metric(
    "Avg resolve",
    f"{metrics['average_resolution_seconds'] / 60:.1f} min",
)

st.divider()

left, right = st.columns([1.6, 1])

with left:
    st.subheader("Shipments")

    awb_search = st.text_input("Search AWB")
    filter_columns = st.columns(3)
    reason_filter = filter_columns[0].selectbox(
        "NDR reason",
        ["All"] + sorted({
            shipment["ndr_reason"]
            for shipment in shipments
            if shipment["ndr_reason"]
        }),
    )
    status_filter = filter_columns[1].selectbox(
        "Status",
        ["All"] + sorted({
            shipment["status"]
            for shipment in shipments
            if shipment["status"]
        }),
    )
    language_filter = filter_columns[2].selectbox(
        "Language",
        ["All"] + sorted({
            shipment["language"]
            for shipment in shipments
            if shipment["language"]
        }),
    )

    visible = []
    for shipment in shipments:
        if awb_search and awb_search.lower() not in shipment["awb"].lower():
            continue
        if reason_filter != "All" and shipment["ndr_reason"] != reason_filter:
            continue
        if status_filter != "All" and shipment["status"] != status_filter:
            continue
        if language_filter != "All" and shipment["language"] != language_filter:
            continue
        visible.append({
            "AWB": shipment["awb"],
            "Status": shipment["status"],
            "NDR reason": shipment["ndr_reason"],
            "Language": shipment["language"],
        })

    if visible:
        selected_shipments = st.dataframe(
            pd.DataFrame(visible),
            use_container_width=True,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
        )
        selection = selected_shipments.selection.rows
        if selection:
            st.session_state["selected_awb"] = visible[selection[0]]["AWB"]
    else:
        st.info("No shipments match the selected filters.")

with right:
    selected_awb = st.session_state.get("selected_awb")
    if selected_awb:
        shipment = next(
            (item for item in shipments if item["awb"] == selected_awb),
            None,
        )
        conversation_path = (
            f"/api/operations/shipments/{quote(selected_awb, safe='')}"
            "/conversation"
        )
        conversation = None
        try:
            conversation = operations_api.get(conversation_path)
        except OperationsAPIError as exc:
            if exc.status_code != 404:
                st.error(str(exc))

        st.subheader("Selected shipment")
        st.write(f"**AWB:** {selected_awb}")

        if shipment:
            st.write(f"**Status:** {shipment['status']}")
            st.write(f"**Reason:** {shipment['ndr_reason'] or 'Unknown'}")

        if conversation:
            conversation_id = conversation["conversation_id"]
            takeover_label = (
                "Resume agent"
                if conversation["human_takeover"]
                else "Take human control"
            )
            if st.button(takeover_label):
                action = "resume" if conversation["human_takeover"] else "takeover"
                params = (
                    {"agent_name": "Operations operator"}
                    if action == "takeover"
                    else None
                )
                try:
                    operations_api.post(
                        f"/api/operations/conversations/{conversation_id}/{action}",
                        params=params,
                    )
                except OperationsAPIError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()

            if st.button("Close conversation"):
                try:
                    operations_api.post(
                        f"/api/operations/conversations/{conversation_id}/close"
                    )
                except OperationsAPIError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()

            st.markdown("**Conversation**")
            for message in conversation["messages"]:
                role = "agent" if message["sender"] == "agent" else message["sender"]
                st.chat_message(role).write(message["text"])

            st.markdown("**Timeline**")
            timeline_path = (
                f"/api/operations/shipments/{quote(selected_awb, safe='')}"
                "/timeline"
            )
            try:
                timeline = operations_api.get(timeline_path)
            except OperationsAPIError as exc:
                st.error(str(exc))
            else:
                if timeline:
                    st.dataframe(
                        pd.DataFrame([{
                            "Event": record["event_type"],
                            "Time": record["timestamp"],
                            "Previous": record["previous_state"],
                            "New": record["new_state"],
                            "Action": record["action_taken"],
                            "Result": record["writeback_result"],
                        } for record in timeline]),
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.caption("No timeline events.")
        else:
            st.info("No conversation exists for this shipment.")
