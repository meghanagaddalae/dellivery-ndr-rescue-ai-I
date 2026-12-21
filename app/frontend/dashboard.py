"""Streamlit operations dashboard."""

import os

import pandas as pd
import streamlit as st

from app.database import init_db
from app.models.conversation import Conversation, ConversationMessage
from app.models.shipment import Shipment
from app.models.timeline import ShipmentTimeline
from app.database import SessionLocal


init_db()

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

with SessionLocal() as session:
    shipments = session.query(Shipment).all()
    conversations = session.query(Conversation).all()

    total = len(shipments)
    contacted = len(conversations)
    resolved = sum(
        1 for conversation in conversations
        if conversation.status in {"resolved", "closed", "opted_out"}
    )
    rescued = sum(
        1 for shipment in shipments
        if shipment.current_status in {
            "reattempt_scheduled",
            "address_updated",
            "prepaid",
        }
    )
    pending = sum(
        1 for conversation in conversations
        if conversation.status in {"in_progress", "pending"}
    )
    resolution_seconds = [
        (conversation.resolved_at - conversation.started_at).total_seconds()
        for conversation in conversations
        if conversation.resolved_at is not None
    ]
    average_seconds = (
        sum(resolution_seconds) / len(resolution_seconds)
        if resolution_seconds
        else 0
    )

metric_columns = st.columns(7)
metric_columns[0].metric("Total NDR", total)
metric_columns[1].metric("Contacted", contacted)
metric_columns[2].metric("Resolved", resolved)
metric_columns[3].metric("Rescued", rescued)
metric_columns[4].metric("Rescue %", f"{(rescued / total * 100):.1f}" if total else "0.0")
metric_columns[5].metric("Pending", pending)
metric_columns[6].metric("Avg resolve", f"{average_seconds / 60:.1f} min")

st.divider()

left, right = st.columns([1.6, 1])

with left:
    st.subheader("Shipments")

    awb_search = st.text_input("Search AWB")
    filter_columns = st.columns(3)
    reason_filter = filter_columns[0].selectbox(
        "NDR reason",
        ["All"] + sorted({
            shipment.ndr_reason
            for shipment in shipments
            if shipment.ndr_reason
        }),
    )
    status_filter = filter_columns[1].selectbox(
        "Status",
        ["All"] + sorted({
            shipment.current_status
            for shipment in shipments
            if shipment.current_status
        }),
    )
    language_filter = filter_columns[2].selectbox(
        "Language",
        ["All"] + sorted({
            shipment.language
            for shipment in shipments
            if shipment.language
        }),
    )

    visible = []
    for shipment in shipments:
        if awb_search and awb_search.lower() not in shipment.awb.lower():
            continue
        if reason_filter != "All" and shipment.ndr_reason != reason_filter:
            continue
        if status_filter != "All" and shipment.current_status != status_filter:
            continue
        if language_filter != "All" and shipment.language != language_filter:
            continue
        visible.append({
            "AWB": shipment.awb,
            "Status": shipment.current_status,
            "NDR reason": shipment.ndr_reason,
            "Language": shipment.language,
        })

    if visible:
        selected_awb = st.dataframe(
            pd.DataFrame(visible),
            use_container_width=True,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
        )
        selection = selected_awb.selection.rows
        if selection:
            st.session_state["selected_awb"] = visible[selection[0]]["AWB"]
    else:
        st.info("No shipments match the selected filters.")

with right:
    selected_awb = st.session_state.get("selected_awb")
    if selected_awb:
        shipment = session.get(Shipment, selected_awb)
        conversation = session.query(Conversation).filter(
            Conversation.awb == selected_awb
        ).order_by(Conversation.started_at.desc()).first()

        st.subheader("Selected shipment")
        st.write(f"**AWB:** {selected_awb}")

        if shipment:
            st.write(f"**Status:** {shipment.current_status}")
            st.write(f"**Reason:** {shipment.ndr_reason or 'Unknown'}")

        if conversation:
            takeover_label = "Resume agent" if conversation.human_takeover else "Take human control"
            if st.button(takeover_label):
                if conversation.human_takeover:
                    conversation.human_takeover = False
                    conversation.human_takeover_by = None
                else:
                    conversation.human_takeover = True
                    conversation.human_takeover_by = "Operations operator"
                    conversation.human_takeover_at = __import__("datetime").datetime.utcnow()
                session.commit()
                st.rerun()

            if st.button("Close conversation"):
                conversation.status = "closed"
                conversation.human_takeover = False
                conversation.resolved_at = __import__("datetime").datetime.utcnow()
                session.commit()
                st.rerun()

            st.markdown("**Conversation**")
            messages = session.query(ConversationMessage).filter(
                ConversationMessage.conversation_id == conversation.id
            ).order_by(ConversationMessage.created_at.asc()).all()
            for message in messages:
                role = "agent" if message.sender == "agent" else message.sender
                st.chat_message(role).write(message.text)

            st.markdown("**Timeline**")
            timeline = session.query(ShipmentTimeline).filter(
                ShipmentTimeline.awb == selected_awb
            ).order_by(ShipmentTimeline.timestamp.asc()).all()
            if timeline:
                st.dataframe(
                    pd.DataFrame([{
                        "Event": record.event_type,
                        "Time": record.timestamp,
                        "Previous": record.previous_state,
                        "New": record.new_state,
                        "Action": record.action_taken,
                        "Result": record.writeback_result,
                    } for record in timeline]),
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.caption("No timeline events.")
        else:
            st.info("No conversation exists for this shipment.")
