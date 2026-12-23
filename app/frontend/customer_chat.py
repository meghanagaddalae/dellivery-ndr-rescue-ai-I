"""Standalone Streamlit customer WhatsApp-style recovery chat."""

import sys
from pathlib import Path

import httpx
import streamlit as st

# Make the repository root available for project imports.
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from app.frontend.backend_url import validate_backend_url

st.set_page_config(
    page_title="Delivery Recovery",
    page_icon="💬",
    layout="centered",
)

st.title("Delivery Recovery")
st.caption("Secure conversation about your failed delivery")

backend_url = st.sidebar.text_input(
    "Backend URL",
    value="http://127.0.0.1:8000",
)
tms_api_key = st.sidebar.text_input(
    "Sandbox API key",
    type="password",
)
awb = st.sidebar.text_input("Shipment AWB")

if "conversation_id" not in st.session_state:
    st.session_state["conversation_id"] = None
if "chat_messages" not in st.session_state:
    st.session_state["chat_messages"] = []

if st.sidebar.button("Start recovery conversation"):
    if not awb or not tms_api_key:
        st.sidebar.error("AWB and TMS API key are required.")
    else:
        try:
            secure_backend_url = validate_backend_url(backend_url)
            response = httpx.post(
                f"{secure_backend_url}/api/eval/conversations",
                json={"awb": awb, "tms_api_key": tms_api_key},
                timeout=20,
            )
            if response.is_success:
                payload = response.json()
                st.session_state["conversation_id"] = payload["conversation_id"]
                st.session_state["chat_messages"] = [
                    {"role": "agent", "text": message["text"]}
                    for message in payload["messages"]
                ]
            else:
                st.sidebar.error("Could not start the recovery conversation.")
        except (httpx.HTTPError, ValueError):
            st.sidebar.error(
                "Backend unavailable or the backend URL is not secure."
            )

for message in st.session_state["chat_messages"]:
    st.chat_message(
        "assistant" if message["role"] == "agent" else "user"
    ).write(message["text"])

customer_text = st.chat_input("Type your response")
if customer_text:
    conversation_id = st.session_state["conversation_id"]
    if not conversation_id:
        st.warning("Start a recovery conversation first.")
    else:
        try:
            secure_backend_url = validate_backend_url(backend_url)
        except ValueError:
            st.session_state["chat_messages"].append({
                "role": "agent",
                "text": "The backend URL is not secure.",
            })
            st.rerun()

        st.session_state["chat_messages"].append({
            "role": "customer",
            "text": customer_text,
        })
        try:
            response = httpx.post(
                (
                    f"{secure_backend_url}/api/eval/conversations/"
                    f"{conversation_id}/messages"
                ),
                json={"text": customer_text},
                timeout=30,
            )
            if response.is_success:
                payload = response.json()
                st.session_state["chat_messages"].extend([
                    {"role": "agent", "text": message["text"]}
                    for message in payload["messages"]
                ])
            else:
                st.session_state["chat_messages"].append({
                    "role": "agent",
                    "text": "The recovery service is temporarily unavailable.",
                })
        except httpx.HTTPError:
            st.session_state["chat_messages"].append({
                "role": "agent",
                "text": "The backend is temporarily unavailable.",
            })
        st.rerun()
