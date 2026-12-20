
import os
import glob
from io import BytesIO
import json
import logging
import re
import requests
from urllib.parse import urlparse
import streamlit as st

from PIL import Image, ImageOps


# Public upload safeguards: bound memory use and normalize provider input.
_V55_MAX_UPLOAD_BYTES = 15 * 1024 * 1024
_V55_MAX_IMAGE_PIXELS = 24_000_000
_V55_MAX_IMAGE_SIDE = 2048


def _v55_validate_and_prepare_upload(raw_bytes):
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise ValueError("The uploaded file is empty or invalid.")
    if len(raw_bytes) > _V55_MAX_UPLOAD_BYTES:
        raise ValueError("The photo is too large. Please upload an image under 15 MB.")

    try:
        with Image.open(BytesIO(raw_bytes)) as probe:
            if probe.format not in ("JPEG", "PNG"):
                raise ValueError("Please upload a valid JPG or PNG image.")
            width, height = probe.size
            if width < 1 or height < 1 or width * height > _V55_MAX_IMAGE_PIXELS:
                raise ValueError("The image dimensions are too large. Please choose a smaller photo.")
            probe.verify()

        with Image.open(BytesIO(raw_bytes)) as source:
            source.load()
            prepared = ImageOps.exif_transpose(source)
            prepared.thumbnail((_V55_MAX_IMAGE_SIDE, _V55_MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
            prepared = prepared.convert("RGB")
            output = BytesIO()
            prepared.save(output, format="JPEG", quality=88, optimize=True)
            return output.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("The image file is damaged or cannot be opened. Please choose another JPG or PNG photo.") from exc
from google import genai
from google.genai import types

from gbif_description_helper_v5_3 import fetch_gbif_description
from paar_translation_helper_v5_3 import (
    load_paar,
    translate_short_text,
)


_APP_PROVIDER_MODE = os.environ.get("PLANT_EXPLORER_PROVIDER_MODE", "combined").strip().lower()
if _APP_PROVIDER_MODE not in {"combined", "plantnet", "gemini"}:
    _APP_PROVIDER_MODE = "combined"

st.set_page_config(
    page_title=(
        "Plant Explorer AI — PlantNet" if _APP_PROVIDER_MODE == "plantnet"
        else "Plant Explorer AI — Gemini Research" if _APP_PROVIDER_MODE == "gemini"
        else "Plant Explorer AI"
    ),
    page_icon="🌿",
    layout="wide"
)

# Separate deployments must never display a stale result from the other provider.
if _APP_PROVIDER_MODE in {"plantnet", "gemini"}:
    _saved_provider = str(
        st.session_state.get("identification_provider")
        or st.session_state.get("identification_error_provider")
        or st.session_state.get("identification_retry_provider")
        or ""
    ).strip().lower()
    if _saved_provider and _saved_provider != _APP_PROVIDER_MODE:
        for _provider_state_key in (
            "identification_result", "identification_provider",
            "identification_original_common_name", "identification_language",
            "identification_error", "identification_error_provider",
            "identification_retry_provider",
        ):
            st.session_state.pop(_provider_state_key, None)


# V5.5.2 BOTANICAL THEME — HIGH READABILITY
st.markdown(
    """
    <style>
    :root {
        --plant-forest: #245B38;
        --plant-leaf: #72A85A;
        --plant-soft: #EAF3E3;
        --plant-cream: #FFF8EA;
        --plant-earth: #A97848;
    }

    .stApp {
        --text-color: #1F3025;
        --secondary-text-color: #26382B;
        --background-color: #FFFCF5;
        --secondary-background-color: #F0F7EA;
        --primary-color: #347A45;
        color: #1F3025 !important;
        background: linear-gradient(
            180deg, #F5FAF1 0%, #FFFCF5 55%, #F5FAF1 100%
        );
    }

    .stAppViewContainer .main .block-container {
        padding: 1.25rem clamp(1rem, 2.2vw, 2.5rem) 1.8rem;
        max-width: 1720px;
        width: 100%;
    }
    div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
        align-items: stretch !important;
        gap: 1.1rem !important;
    }
    div.st-key-v5512_three_panel_layout [data-testid="column"] {
        min-width: 0 !important;
        display: flex !important;
    }
    div.st-key-v5512_photo_panel,
    div.st-key-v5512_gemini_panel,
    div.st-key-v5512_plantnet_panel {
        box-sizing: border-box !important;
        width: 100% !important;
        min-height: 440px !important;
        height: 440px !important;
        display: flex !important;
        flex-direction: column !important;
        padding: 1rem !important;
        border: 1px solid #B8CFAC !important;
        border-radius: 18px !important;
        background: rgba(255,255,255,0.92) !important;
    }
    /* Keep the three desktop panels equal; photo dimensions never set card height. */
    div.st-key-v5512_photo_panel [data-testid="stImage"] img {
        max-height: 265px !important;
        width: auto !important;
        max-width: 100% !important;
        object-fit: contain !important;
    }
    div.st-key-v5512_gemini_panel [data-testid="stButton"],
    div.st-key-v5512_plantnet_panel [data-testid="stButton"] {
        margin-top: auto !important;
        padding-top: 0.8rem !important;
    }
    /* Distinct provider button treatments. */
    div.st-key-v5511_gemini_identify button {
        background: #347A45 !important;
        border-color: #245B38 !important;
        color: #FFFFFF !important;
    }
    div.st-key-v5511_plantnet_identify button {
        background: #E5F0DE !important;
        border: 2px solid #6D9D54 !important;
        color: #244B2C !important;
    }
    div.st-key-v5511_plantnet_identify button:hover {
        background: #D2E5C8 !important;
        color: #183B24 !important;
    }
    /* Candidate cards stretch to a common row height on desktop. */
    div.st-key-v5511_plantnet_candidate_grid > div[data-testid="stHorizontalBlock"] {
        align-items: stretch !important;
    }
    div.st-key-v5511_plantnet_candidate_grid [data-testid="column"] {
        display: flex !important;
        min-width: 0 !important;
    }
    div.st-key-v5511_plantnet_candidate_grid [data-testid="column"] > div {
        display: flex !important;
        width: 100% !important;
    }
    div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] {
        width: 100% !important;
        height: 100% !important;
        box-sizing: border-box !important;
    }
    div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] > div[data-testid="stVerticalBlock"] {
        height: 100% !important;
        display: flex !important;
        flex-direction: column !important;
    }
    @media (max-width: 900px) and (min-width: 641px) {
        div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
        }
        div.st-key-v5512_three_panel_layout [data-testid="column"] {
            width: 100% !important;
            max-width: 100% !important;
            flex: 0 0 100% !important;
            min-width: 0 !important;
        }
        div.st-key-v5512_photo_panel,
        div.st-key-v5512_gemini_panel,
        div.st-key-v5512_plantnet_panel { min-height: 0 !important; height: auto !important; }
    }
    @media (min-width: 901px) {
        div.st-key-v5512_photo_panel h3 {
            font-size: 1.08rem !important;
            line-height: 1.3 !important;
        }
        div.st-key-v5512_three_panel_layout [data-testid="stImage"] {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            min-width: 0 !important;
            margin-left: auto !important;
            margin-right: auto !important;
        }
        div.st-key-v5512_photo_panel [data-testid="stImage"] img {
            display: block !important;
            box-sizing: border-box !important;
            width: auto !important;
            height: auto !important;
            max-width: 100% !important;
            max-height: 265px !important;
            object-fit: contain !important;
            object-position: center center !important;
            margin: auto !important;
        }
        /* Keep Streamlit's image expand control visible against the photo card. */
        div.st-key-v5512_photo_panel [data-testid="stImage"] button {
            background: #245B38 !important;
            color: #FFFFFF !important;
            border: 2px solid #FFFFFF !important;
            box-shadow: 0 1px 5px rgba(0,0,0,0.35) !important;
            opacity: 1 !important;
        }
        div.st-key-v5512_photo_panel [data-testid="stImage"] button svg {
            fill: #FFFFFF !important;
            color: #FFFFFF !important;
        }
    }

    /* Strong, consistent text contrast across the whole app. */
    .stApp,
    .stApp p,
    .stApp label,
    .stApp li,
    .stApp span,
    .stApp small,
    .stApp [data-testid="stMarkdownContainer"],
    .stApp [data-testid="stMarkdownContainer"] *,
    .stApp [data-testid="stWidgetLabel"],
    .stApp [data-testid="stRadio"] label,
    .stApp [data-testid="stRadio"] p,
    .stApp [data-testid="stFileUploader"] section,
    .stApp [data-testid="stFileUploader"] small,
    .stApp [data-testid="stFileUploader"] span {
        color: #1F3025 !important;
    }

    /* Captions must not appear faded on the cream background. */
    .stApp [data-testid="stCaptionContainer"],
    .stApp [data-testid="stCaptionContainer"] *,
    .stApp .stCaption,
    .stApp .stCaption * {
        color: #34483A !important;
        opacity: 1 !important;
    }

    h1, h2, h3 {
        color: #245B38 !important;
        letter-spacing: -0.02em;
    }

    /* Language options. */
    .stApp [data-testid="stRadio"] div[role="radio"] p {
        color: #1F3025 !important;
        opacity: 1 !important;
    }

    /* Primary Identify Plant button. */
    div.stButton > button[kind="primary"] {
        background: #347A45 !important;
        border: 1px solid #245B38 !important;
        color: #FFFFFF !important;
        border-radius: 14px;
        min-height: 3rem;
        font-weight: 700;
        transition: background 0.2s ease;
    }

    div.stButton > button[kind="primary"] *,
    div.stButton > button[kind="primary"]:hover,
    div.stButton > button[kind="primary"]:hover * {
        color: #FFFFFF !important;
    }

    div.stButton > button[kind="primary"]:hover {
        background: #245B38 !important;
        border-color: #245B38 !important;
    }

    /* Upload area. */
    div[data-testid="stFileUploader"] {
        background: #F0F7EA !important;
        border: 1px dashed #72A85A;
        border-radius: 16px;
        padding: 0.5rem;
    }

    div[data-testid="stFileUploader"] section {
        background: #F0F7EA !important;
    }

    div[data-testid="stFileUploader"] button {
        background: #FFFFFF !important;
        color: #1F3025 !important;
        border: 1px solid #829A7B !important;
    }

    /* Preserve the original expander container appearance. */
    div[data-testid="stExpander"] {
        border: 1px solid #B8CFAC !important;
        border-radius: 15px !important;
        background: rgba(255, 255, 255, 0.94) !important;
        overflow: hidden;
    }

    /* Expander headings: neutral touch states and accessible green keyboard focus. */
    div[data-testid="stExpander"] summary,
    div[data-testid="stExpander"] summary *,
    div[data-testid="stExpander"] summary:hover,
    div[data-testid="stExpander"] summary:hover *,
    div[data-testid="stExpander"] summary:active,
    div[data-testid="stExpander"] summary:active * {
        color: #245B38 !important;
        background: transparent !important;
        -webkit-tap-highlight-color: transparent !important;
    }

    /* Remove Streamlit's built-in interaction shadow. */
    div[data-testid="stExpander"] summary:focus,
    div[data-testid="stExpander"] summary:focus *,
    div[data-testid="stExpander"] summary:active,
    div[data-testid="stExpander"] summary:active * {
        box-shadow: none !important;
        outline: none !important;
        background: transparent !important;
    }

    /* Keep a clear keyboard focus indicator. */
    div[data-testid="stExpander"] summary:focus-visible {
        outline: 2px solid #347A45 !important;
        outline-offset: 3px !important;
        border-radius: 8px !important;
        box-shadow: none !important;
    }

    div[data-testid="stMetric"] {
        background: #F0F7EA;
        border: 1px solid #C4D9B8;
        border-radius: 13px;
        padding: 0.7rem;
    }

    /* V5.5.5 botanical styling for PNG and PDF downloads. */
    div[data-testid="stDownloadButton"] button {
        background: #E5F0DE !important;
        color: #1F3025 !important;
        border: 1px solid #72A85A !important;
        border-radius: 13px !important;
        min-height: 2.8rem;
        font-weight: 700 !important;
    }

    div[data-testid="stDownloadButton"] button *,
    div[data-testid="stDownloadButton"] button span {
        color: #1F3025 !important;
    }

    div[data-testid="stDownloadButton"] button:hover {
        background: #347A45 !important;
        border-color: #245B38 !important;
    }

    div[data-testid="stDownloadButton"] button:hover *,
    div[data-testid="stDownloadButton"] button:hover span {
        color: #FFFFFF !important;
    }


    /* V5.5.5 consolidated botanical UI colour correction */

    /* Text, number, date and multiline input fields. */
    div[data-testid="stTextInput"] input,
    div[data-testid="stNumberInput"] input,
    div[data-testid="stDateInput"] input,
    div[data-testid="stTextArea"] textarea {
        background: #FFFFFF !important;
        color: #1F3025 !important;
        border: 1px solid #B8CFAC !important;
        border-radius: 10px !important;
    }

    div[data-testid="stTextInput"] input:focus,
    div[data-testid="stNumberInput"] input:focus,
    div[data-testid="stDateInput"] input:focus,
    div[data-testid="stTextArea"] textarea:focus {
        border-color: #347A45 !important;
        box-shadow: 0 0 0 2px rgba(114, 168, 90, 0.20) !important;
    }

    /* Select boxes and dropdown controls. */
    div[data-testid="stSelectbox"] [data-baseweb="select"] > div,
    div[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
        background: #FFFFFF !important;
        color: #1F3025 !important;
        border-color: #B8CFAC !important;
        border-radius: 10px !important;
    }

    /* Secondary buttons use the same botanical palette. */
    div.stButton > button[kind="secondary"] {
        background: #E5F0DE !important;
        color: #1F3025 !important;
        border: 1px solid #72A85A !important;
        border-radius: 13px !important;
        font-weight: 600 !important;
    }

    div.stButton > button[kind="secondary"]:hover {
        background: #347A45 !important;
        border-color: #245B38 !important;
        color: #FFFFFF !important;
    }

    div.stButton > button[kind="secondary"]:hover * {
        color: #FFFFFF !important;
    }

    /* Bordered cards and containers. */
    div[data-testid="stVerticalBlockBorderWrapper"] {
        border-color: #B8CFAC !important;
        border-radius: 14px !important;
        background: rgba(255, 255, 255, 0.88);
    }

    /* Alerts: style Streamlit's visible inner container. */
    div[data-testid="stAlert"] {
        background: transparent !important;
        border: 0 !important;
        box-shadow: none !important;
        opacity: 1 !important;
    }

    div[data-testid="stAlert"] > div[data-testid="stAlertContainer"] {
        border: 1px solid #72A85A !important;
        border-left: 5px solid #347A45 !important;
        border-radius: 14px !important;
        opacity: 1 !important;
        background: #E5F0DE !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) {
        background: #E7F1FA !important;
        border-color: #8AB4D6 !important;
        border-left-color: #28628F !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) {
        background: #E5F0DE !important;
        border-color: #72A85A !important;
        border-left-color: #347A45 !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {
        background: #FFF9EC !important;
        border-color: #D6B96C !important;
        border-left-color: #B78A2F !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {
        background: #FBE8E7 !important;
        border-color: #D99A96 !important;
        border-left-color: #A83232 !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) *,
    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) p {
        color: #183B56 !important;
        opacity: 1 !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) *,
    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) p {
        color: #1F3025 !important;
        opacity: 1 !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) *,
    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) p {
        color: #1F3025 !important;
        opacity: 1 !important;
    }

    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) *,
    div[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) p {
        color: #702525 !important;
        opacity: 1 !important;
    }

    /* Desktop image sizing only; mobile layout remains unchanged. */
    @media (min-width: 641px) {
        div[data-testid="stImage"] img {
            max-width: 400px !important;
            width: 100% !important;
            height: auto !important;
            display: block;
            margin-left: auto !important;
            margin-right: auto !important;
        }
    }

    /* V5.5.16: Clamp publication abstract visually to three lines; keep source data intact. */
    div.st-key-v5516_publication_abstract [data-testid="stMarkdownContainer"] p {
        display: -webkit-box !important;
        -webkit-box-orient: vertical !important;
        -webkit-line-clamp: 3 !important;
        overflow: hidden !important;
        line-clamp: 3 !important;
    }

    /* V5.5.13: Slightly larger English-only introductory text. */
    div.st-key-v5513_english_intro
    [data-testid="stCaptionContainer"] p {
        font-size: 1.05rem !important;
        line-height: 1.55 !important;
    }

    /* Enlarge only the English language option. */
    div.st-key-language [role="radiogroup"] label:first-of-type p {
        font-size: 1.05rem !important;
    }

    /* Visible, high-contrast image expand control. */
    div[data-testid="stImage"] button[aria-label="View fullscreen"],
    div[data-testid="stImage"] button[data-testid="stImageExpandButton"] {
        background: #245B38 !important;
        border: 2px solid #FFFFFF !important;
        color: #FFFFFF !important;
        opacity: 1 !important;
        box-shadow: 0 1px 5px rgba(0, 0, 0, 0.35) !important;
    }

    div[data-testid="stImage"] button[aria-label="View fullscreen"] *,
    div[data-testid="stImage"] button[data-testid="stImageExpandButton"] * {
        color: #FFFFFF !important;
        fill: #FFFFFF !important;
        opacity: 1 !important;
    }

    div[data-testid="stImage"] button[aria-label="View fullscreen"]:focus-visible,
    div[data-testid="stImage"] button[data-testid="stImageExpandButton"]:focus-visible {
        outline: 3px solid #72A85A !important;
        outline-offset: 2px;
    }

    /* Keep the welcome sentence on a compact two-line-friendly card
       without changing its established Tamil font size. */
    div[role="note"] {
        letter-spacing: 0;
        line-height: 1.4 !important;
        overflow-wrap: normal !important;
        word-break: normal !important;
    }



    /* Accessible checkbox and radio accent. */
    .stApp input[type="checkbox"],
    .stApp input[type="radio"] {
        accent-color: #347A45;
    }

    /* Match ordinary English body copy to the introductory 1.05rem size.
       The rule activates only while English is selected; headings stay unchanged. */
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp p,
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp li,
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp [data-testid="stCaptionContainer"] *,
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp [data-testid="stWidgetLabel"] {
        font-size: 1.05rem !important;
        line-height: 1.55 !important;
    }

    /* V5.5.12 mobile layout: stack the three panels; keep each full-width. */
    @media (max-width: 640px) {
        div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
            gap: 0.85rem !important;
        }
        div.st-key-v5512_three_panel_layout [data-testid="column"] {
            width: 100% !important;
            max-width: 100% !important;
            flex: 0 0 100% !important;
            min-width: 0 !important;
        }
        div.st-key-v5512_photo_panel,
        div.st-key-v5512_gemini_panel,
        div.st-key-v5512_plantnet_panel {
            min-height: 0 !important;
            height: auto !important;
            padding: 0.85rem !important;
        }
        div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            gap: 0.55rem !important;
        }
        div.st-key-v5512_gemini_panel [data-testid="stButton"],
        div.st-key-v5512_plantnet_panel [data-testid="stButton"] {
            margin-top: 0.35rem !important;
            padding-top: 0 !important;
        }
        /* Compact the nested result wrappers without removing the outer result card. */
        div.st-key-v5511_plantnet_results div[data-testid="stVerticalBlockBorderWrapper"]:has(.st-key-v5511_plantnet_candidate_grid) {
            border: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        div.st-key-v5511_plantnet_results div[data-testid="stVerticalBlockBorderWrapper"]:has(.st-key-v5511_plantnet_candidate_grid) > div[data-testid="stVerticalBlock"] {
            padding: 0 !important;
            gap: 0.45rem !important;
        }
        div.st-key-v5511_gemini_results div[data-testid="stVerticalBlockBorderWrapper"]:not(:first-child) {
            border-color: transparent !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        div.st-key-v5511_gemini_results div[data-testid="stVerticalBlockBorderWrapper"]:not(:first-child) > div[data-testid="stVerticalBlock"] {
            padding: 0 !important;
        }
        /* Reduce nested PlantNet wrappers while keeping content width comfortable. */
        div.st-key-v5511_plantnet_results div[data-testid="stVerticalBlockBorderWrapper"]:has(div.st-key-v5511_plantnet_candidate_grid) {
            border-color: transparent !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        div.st-key-v5511_plantnet_results p,
        div.st-key-v5511_plantnet_results li {
            overflow-wrap: break-word !important;
            word-break: normal !important;
        }
    }

    /* V5.5.14 — desktop-inspired visual hierarchy adapted to a real phone viewport. */
    @media (max-width: 640px) {
        .stAppViewContainer .main .block-container {
            padding: 0.9rem 0.85rem 1.2rem !important;
        }

        /* Present the uploaded-photo and action area as one clear, rounded feature card. */
        div.st-key-v5514_upload_layout {
            box-sizing: border-box;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
            padding: 0.65rem 0.45rem 0.8rem;
            border: 1px solid #B8CFAC;
            overflow-x: clip;
            border-radius: 18px;
            background: linear-gradient(145deg, #FFFFFF 0%, #F0F7EA 100%);
            box-shadow: 0 3px 12px rgba(36, 91, 56, 0.08);
        }

        /* Restore the original mobile flow: photo first, Ready to explore below. */
        div.st-key-v5514_upload_layout [data-testid="stHorizontalBlock"],
        div.st-key-v5514_upload_layout .stHorizontalBlock {
            display: flex !important;
            flex-direction: column !important;
            grid-template-columns: minmax(0, 1fr) !important;
            flex-wrap: nowrap !important;
            align-items: stretch !important;
            gap: 0.9rem !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
            box-sizing: border-box !important;
        }

        div.st-key-v5514_upload_layout [data-testid="column"],
        div.st-key-v5514_upload_layout .stColumn {
            box-sizing: border-box !important;
            flex: 0 0 100% !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
            padding: 0 !important;
            overflow-wrap: anywhere !important;
        }

        div.st-key-v5514_upload_layout [data-testid="column"] > div {
            min-width: 0 !important;
            max-width: 100% !important;
        }

        /* Center the photo and action sections as two distinct mobile blocks. */
        div.st-key-v5514_photo_content,
        div.st-key-v5514_action_content {
            width: 100% !important;
            max-width: 480px !important;
            margin-left: auto !important;
            margin-right: auto !important;
            text-align: center !important;
        }

        div.st-key-v5514_photo_content [data-testid="stImage"] {
            width: 100%;
            text-align: center;
        }

        div.st-key-v5514_action_content h3,
        div.st-key-v5514_action_content p,
        div.st-key-v5514_action_content [role="note"] {
            text-align: center !important;
        }

        div.st-key-v5514_action_content div.stButton > button {
            display: flex !important; align-items: center !important;
            justify-content: center !important; text-align: center !important;
            padding: 0.7rem 1rem !important; line-height: 1.35 !important;
        }

        div.st-key-v5514_action_content div.stButton > button {
            width: 100% !important;
            max-width: 360px !important;
            margin-left: auto !important;
            margin-right: auto !important;
        }

        div.st-key-v5514_upload_layout [data-testid="stImage"] img {
            display: block;
            width: 100% !important;
            max-width: 100% !important;
            max-height: none !important;
            height: auto !important;
            object-fit: contain;
            margin: 0 auto !important;
            border-radius: 13px;
        }

        div.st-key-v5514_upload_layout [data-testid="stImage"] figcaption {
            text-align: center;
            margin-top: 0.45rem;
        }

        div.st-key-v5514_upload_layout h3 {
            margin-top: 0.15rem;
            margin-bottom: 0.35rem;
            text-align: center;
        }

        div.st-key-v5514_upload_layout [data-testid="stMarkdownContainer"] p {
            margin-bottom: 0.7rem;
            text-align: center;
            overflow-wrap: anywhere;
        }

        div.st-key-v5514_upload_layout [role="note"] {
            text-align: center !important;
        }

        div.st-key-v5514_upload_layout div.stButton > button {
            min-height: 3.15rem;
            border-radius: 14px !important;
            white-space: normal;
            line-height: 1.35;
        }

        /* English-only intro remains slightly larger; Tamil text is not overridden. */
        div.st-key-v5513_english_intro [data-testid="stCaptionContainer"] p {
            font-size: 1.05rem !important;
            line-height: 1.55 !important;
        }

        /* Prevent long labels or scientific names from forcing horizontal scrolling. */
        .stApp .main .block-container,
        .stApp [data-testid="stMarkdownContainer"],
        .stApp [data-testid="stCaptionContainer"] {
            min-width: 0;
            overflow-wrap: anywhere;
        }
    }

    /* V5.5.14 action alignment: center the Ready title and button label evenly. */
    div.st-key-v5514_action_content h3 { text-align: center !important; width: 100%; }
    div.st-key-v5514_action_content div.stButton > button {
        display: flex !important; align-items: center !important;
        justify-content: center !important; text-align: center !important;
        padding: 0.7rem 1rem !important; line-height: 1.35 !important;
    }

    /* Mobile-only Ready to explore text alignment. Desktop retains centered button text. */
    @media (max-width: 640px) {
        div.st-key-v5514_action_content h3,
        div.st-key-v5514_action_content p,
        div.st-key-v5514_action_content [role="note"] {
            text-align: left !important;
        }
        div.st-key-v5514_action_content div.stButton > button {
            justify-content: flex-start !important;
            text-align: left !important;
        }
        div.st-key-v5514_action_content div.stButton > button p,
        div.st-key-v5514_action_content div.stButton > button span {
            text-align: left !important;
        }
    }

    /* V5.5.16 mobile-only Gemini section hierarchy. */
    @media (max-width: 640px) {
        div.st-key-v5511_gemini_results > div[data-testid="stVerticalBlockBorderWrapper"] {
            border: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
        }
        /* PlantNet: retain the single outer result frame; remove each nested
           candidate frame so text and reference details get the full width. */
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] {
            border: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
            width: 100% !important;
        }
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] > div[data-testid="stVerticalBlock"] {
            padding: 0 !important;
            gap: 0.55rem !important;
        }
        .stApp div.st-key-v5511_plantnet_candidate_grid p,
        .stApp div.st-key-v5511_plantnet_candidate_grid li,
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stMarkdownContainer"] p,
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stCaptionContainer"],
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stCaptionContainer"] * {
            font-size: 1rem !important;
            line-height: 1.5 !important;
        }
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stAlert"] p {
            font-size: 0.95rem !important;
            line-height: 1.45 !important;
        }
        .stApp div.st-key-v5511_plantnet_candidate_grid h3 {
            font-size: 1.05rem !important;
            line-height: 1.4 !important;
        }

        /* Gemini: keep the same headings, sections and order; remove only the
           nested frame around the detailed information group on phone screens. */
        .stApp div.st-key-v5511_gemini_uses_safety_group [data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5511_gemini_scientific_evidence_group [data-testid="stVerticalBlockBorderWrapper"] {
            border: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        .stApp div.st-key-v5511_gemini_uses_safety_group [data-testid="stVerticalBlockBorderWrapper"] > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5511_gemini_scientific_evidence_group [data-testid="stVerticalBlockBorderWrapper"] > div[data-testid="stVerticalBlock"] {
            padding: 0 !important;
        }
    }

    /* V5.5.18 mobile-only spacing and readable inner padding for the three top panels. */
    @media (max-width: 640px) {
        .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
            gap: 0.9rem !important;
            row-gap: 0.9rem !important;
        }
        .stApp div.st-key-v5512_photo_panel,
        .stApp div.st-key-v5512_gemini_panel,
        .stApp div.st-key-v5512_plantnet_panel {
            box-sizing: border-box !important;
            width: 100% !important;
            margin: 0 0 0.15rem 0 !important;
            padding: 0.9rem !important;
            border: 1px solid #B8CFAC !important;
            border-radius: 16px !important;
            background: rgba(255,255,255,0.96) !important;
        }
        .stApp div.st-key-v5512_photo_panel > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5512_gemini_panel > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5512_plantnet_panel > div[data-testid="stVerticalBlock"] {
            padding: 0.15rem !important;
            gap: 0.65rem !important;
        }

        /* Fit the reference photo to the available candidate-card width. */
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            max-width: 100% !important;
            margin-left: auto !important;
            margin-right: auto !important;
            text-align: center !important;
        }
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] img {
            display: block !important;
            width: 100% !important;
            max-width: 100% !important;
            height: auto !important;
            max-height: 190px !important;
            object-fit: contain !important;
            object-position: center center !important;
            margin: 0 auto !important;
        }

        /* Publication warnings are notices, not publication records. */
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] {
            border: 2px solid #D6A84F !important;
            border-left: 6px solid #A66B18 !important;
            border-radius: 12px !important;
            background: #FFF4D8 !important;
            padding: 0.75rem 0.85rem !important;
            margin: 0.65rem 0 !important;
            box-shadow: 0 1px 4px rgba(120, 82, 20, 0.12) !important;
        }
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] *,
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] p {
            color: #593B12 !important;
            opacity: 1 !important;
        }
    }

    /* Tighten vertical spacing between the three mobile provider panels.
       Scope is limited to the phone layout; desktop spacing stays unchanged. */
    @media (max-width: 640px) {
        .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            gap: 0.3rem !important;
            row-gap: 0.3rem !important;
        }
        .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] > div[data-testid="column"] {
            padding-top: 0 !important;
            padding-bottom: 0 !important;
            margin-top: 0 !important;
            margin-bottom: 0 !important;
        }
        .stApp div.st-key-v5512_photo_panel,
        .stApp div.st-key-v5512_gemini_panel,
        .stApp div.st-key-v5512_plantnet_panel {
            margin-top: 0 !important;
            margin-bottom: 0 !important;
        }
        .stApp div.st-key-v5512_three_panel_layout [data-testid="column"] > div[data-testid="stVerticalBlock"] {
            gap: 0.3rem !important;
            row-gap: 0.3rem !important;
        }
    }

    /* V5.5.21: explicit mobile-only spacers; desktop panel layout stays unchanged. */
    .stApp .v5521-mobile-panel-spacer {
        display: none !important;
        height: 0 !important;
        margin: 0 !important;
        padding: 0 !important;
    }
    @media (max-width: 640px) {
        .stApp .v5521-mobile-panel-spacer {
            display: block !important;
            width: 100% !important;
            height: 1.1rem !important;
            min-height: 1.1rem !important;
        }
        .stApp div[data-testid="stMarkdown"]:has(.v5521-mobile-panel-spacer) {
            margin: 0 !important;
            padding: 0 !important;
        }
    }

    /* V5.5.22: matched English/Tamil title and footer text sizing. */
    .stApp .v5522-app-title {
        font-size: 1.55rem !important;
        line-height: 1.35 !important;
        font-weight: 700 !important;
        margin: 0.25rem 0 0.45rem 0 !important;
    }

    /* V5.5.31 desktop-only hierarchy: enlarge the app title in either language. */
    @media (min-width: 901px) {
        .stApp .v5522-app-title {
            font-size: 1.85rem !important;
            line-height: 1.3 !important;
        }
    }
    /* V5.5.23: Give each footer line its own clear, consistently aligned heading row. */
    .stApp .v5522-footer-heading,
    .stApp .v5522-footer-brand {
        display: block !important;
        width: 100% !important;
        box-sizing: border-box !important;
        text-align: left !important;
        overflow-wrap: anywhere !important;
        line-height: 1.5 !important;
        font-size: 1.15rem !important;
    }
    .stApp .v5522-footer-heading {
        font-weight: 650 !important;
        margin: 0.2rem 0 0.85rem 0 !important;
    }
    .stApp .v5522-footer-brand {
        font-weight: 600 !important;
        margin: 0.55rem 0 0.2rem 0 !important;
    }

    /* V5.5.35: Desktop English footer headline and following line match the app-title scale. */
    @media (min-width: 901px) {
        body:has(.v5534-english-mode) .stApp .v5522-footer-heading,
        body:has(.v5534-english-mode) .stApp .v5522-footer-brand {
            font-size: 1.85rem !important;
            line-height: 1.3 !important;
        }
    }

    /* V5.5.24: Tamil-only refinements for the upload/provider cards. */
    body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stCaptionContainer"],
    body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] figcaption {
        text-align: center !important;
        width: 100% !important;
        justify-content: center !important;
    }
    /* V5.5.25: Center the English photo caption beneath the uploaded image too. */
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stCaptionContainer"],
    body:has(div.st-key-language [role="radio"]:first-of-type[aria-checked="true"]) .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] figcaption {
        text-align: center !important;
        width: 100% !important;
        justify-content: center !important;
    }
    body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_gemini_panel [data-testid="stButton"],
    body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_plantnet_panel [data-testid="stButton"] {
        margin-top: auto !important;
        margin-bottom: auto !important;
        padding-top: 0.55rem !important;
        padding-bottom: 0.55rem !important;
        align-self: stretch !important;
    }
    @media (max-width: 640px) {
        body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            row-gap: 1.35rem !important;
            gap: 1.35rem !important;
        }
        body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp .v5521-mobile-panel-spacer {
            height: 1.35rem !important;
        }
    }
    @media (min-width: 641px) {
        body:has(div.st-key-language [role="radio"]:last-of-type[aria-checked="true"]) .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            column-gap: 1.35rem !important;
        }
    }

    /* V5.5.35: Desktop English Plant Photography heading size. */
    @media (min-width: 901px) {
        body:has(.v5534-english-mode) .stApp div.st-key-v5512_photo_panel h3 {
            font-size: 1.40rem !important;
            line-height: 1.3 !important;
        }
    }

    /* V5.5.26: Match the footer's 1.15rem size across small text lines in both languages. */
    .stApp p,
    .stApp li,
    .stApp small,
    .stApp label,
    .stApp figcaption,
    .stApp [data-testid="stCaptionContainer"],
    .stApp [data-testid="stCaptionContainer"] *,
    .stApp [data-testid="stWidgetLabel"],
    .stApp [data-testid="stMarkdownContainer"] p,
    .stApp [data-testid="stMarkdownContainer"] li,
    .stApp [data-testid="stAlert"] p,
    .stApp [data-testid="stExpander"] summary {
        font-size: 1.15rem !important;
        line-height: 1.5 !important;
    }

    /* Center both English and Tamil photo captions directly below the uploaded image. */
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stCaptionContainer"],
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stImageCaption"],
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] figcaption {
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
        width: 100% !important;
        text-align: center !important;
        margin: 0.45rem auto 0 !important;
    }
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stCaptionContainer"] p,
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] [data-testid="stImageCaption"] p,
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] figcaption p {
        width: 100% !important;
        text-align: center !important;
        margin-left: auto !important;
        margin-right: auto !important;
    }


    /* V5.5.36: Match main-branch native image sizing while centering it in the photo card. */
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] {
        display: flex !important;
        flex-direction: column !important;
        align-items: center !important;
        justify-content: center !important;
        width: 100% !important;
        max-width: 100% !important;
        min-width: 0 !important;
        margin: auto !important;
        text-align: center !important;
    }
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] > img,
    .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] img {
        display: block !important;
        box-sizing: border-box !important;
        width: auto !important;
        height: auto !important;
        max-width: 100% !important;
        max-height: 265px !important;
        object-fit: contain !important;
        object-position: center center !important;
        margin: auto !important;
    }

    /* V5.5.36: Tamil language prompt uses the same plain typography as English. */
    .stApp .v5534-tamil-prompt {
        font-size: inherit !important;
        line-height: inherit !important;
        font-weight: inherit !important;
        background: transparent !important;
        color: inherit !important;
        padding: 0 !important;
        border: 0 !important;
        text-decoration: none !important;
    }

    /* V5.5.36: Center the native-size image wrapper in the available desktop card space. */
    @media (min-width: 901px) {
        .stApp div.st-key-v5512_photo_panel > div[data-testid="stVerticalBlock"] {
            justify-content: center !important;
        }
        .stApp div.st-key-v5512_photo_panel [data-testid="stImage"] {
            align-self: center !important;
            flex: 0 1 auto !important;
            margin: auto !important;
        }
    }

    /* V5.5.36: Compact provider cards on phones: title, one-line purpose and action only. */
    @media (max-width: 640px) {
        .stApp div.st-key-v5512_gemini_panel,
        .stApp div.st-key-v5512_plantnet_panel {
            min-height: 0 !important;
            height: auto !important;
            padding: 0.75rem !important;
            gap: 0.35rem !important;
        }
        .stApp div.st-key-v5512_gemini_panel [data-testid="stCaptionContainer"],
        .stApp div.st-key-v5512_plantnet_panel [data-testid="stCaptionContainer"] {
            display: none !important;
        }
        .stApp div.st-key-v5512_gemini_panel h3,
        .stApp div.st-key-v5512_plantnet_panel h3 {
            margin: 0 0 0.15rem 0 !important;
            font-size: 1rem !important;
            line-height: 1.25 !important;
        }
        .stApp div.st-key-v5512_gemini_panel p,
        .stApp div.st-key-v5512_plantnet_panel p {
            margin: 0 !important;
            font-size: 0.82rem !important;
            line-height: 1.25 !important;
        }
        .stApp div.st-key-v5512_gemini_panel [data-testid="stButton"],
        .stApp div.st-key-v5512_plantnet_panel [data-testid="stButton"] {
            margin-top: 0.2rem !important;
            padding: 0 !important;
        }
        .stApp div.st-key-v5512_gemini_panel button,
        .stApp div.st-key-v5512_plantnet_panel button {
            min-height: 2.35rem !important;
            padding: 0.35rem 0.55rem !important;
            font-size: 0.78rem !important;
            line-height: 1.15 !important;
            white-space: normal !important;
        }
        .stApp .v5521-mobile-panel-spacer {
            height: 0.65rem !important;
            min-height: 0.65rem !important;
        }
        /* V5.5.38: Mobile alert text stays fully inside the visible bordered box.
           Apply padding/alignment to Streamlit's actual inner alert container,
           not the outer wrapper. Keep natural Tamil word wrapping and auto height. */
        .stApp div[data-testid="stAlert"] {
            box-sizing: border-box !important;
            width: 100% !important;
            min-width: 0 !important;
            padding: 0 !important;
            margin: 0.45rem 0 !important;
            overflow: visible !important;
        }
        .stApp div[data-testid="stAlert"] > div[data-testid="stAlertContainer"] {
            box-sizing: border-box !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            min-width: 0 !important;
            min-height: 0 !important;
            height: auto !important;
            padding: 0.75rem 0.9rem !important;
            margin: 0 !important;
            overflow: visible !important;
        }
        .stApp div[data-testid="stAlertContainer"] [data-testid^="stAlertContent"] {
            box-sizing: border-box !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            flex: 1 1 auto !important;
            min-width: 0 !important;
            width: 100% !important;
            margin: 0 !important;
            padding: 0 !important;
            text-align: center !important;
        }
        .stApp div[data-testid="stAlertContainer"] p,
        .stApp div[data-testid="stAlertContainer"] li {
            box-sizing: border-box !important;
            max-width: 100% !important;
            font-size: 0.78rem !important;
            line-height: 1.45 !important;
            margin: 0.1rem 0 !important;
            padding: 0 !important;
            white-space: normal !important;
            overflow: visible !important;
            overflow-wrap: break-word !important;
            word-break: normal !important;
            text-align: center !important;
            text-overflow: clip !important;
        }
        .stApp div[data-testid="stAlertContainer"] ul,
        .stApp div[data-testid="stAlertContainer"] ol {
            box-sizing: border-box !important;
            max-width: 100% !important;
            margin: 0.2rem 0 !important;
            padding-left: 1.25rem !important;
        }
    }

    /* Provider result photo: compact on desktop, full-width on mobile. */
    @media (max-width: 640px) {
        .stApp div.st-key-v55_result_photo_layout [data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
            width: 100% !important;
        }
        .stApp div.st-key-v55_result_photo_layout [data-testid="column"] {
            width: 100% !important;
            max-width: 100% !important;
            flex: 0 0 100% !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        .stApp div.st-key-v55_result_photo_layout [data-testid="column"]:nth-child(2) {
            display: none !important;
        }
    }

    /* V5.5.35: Keep the requested Tamil photo-panel heading size in global CSS,
       rather than emitting a standalone media rule from the language-switch block. */
    @media (max-width: 640px) {
        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_photo_panel h3 {
            font-size: 1.08rem !important;
            line-height: 1.3 !important;
        }
    }

        /* V5.5.20 responsive cleanup: center photos, establish heading hierarchy,
       and clamp publication abstracts on desktop and mobile. */
    div.st-key-v5512_photo_panel [data-testid="stImage"] {
        display:flex !important; flex-direction:column !important;
        align-items:center !important; justify-content:center !important;
        width:100% !important; text-align:center !important;
    }
    div.st-key-v5512_photo_panel [data-testid="stImage"] img {
        display:block !important; margin-left:auto !important; margin-right:auto !important;
        object-position:center center !important;
    }
    div[class*="st-key-v5516_publication_abstract_"] [data-testid="stMarkdownContainer"] p {
        display:-webkit-box !important; -webkit-box-orient:vertical !important;
        -webkit-line-clamp:3 !important; line-clamp:3 !important; overflow:hidden !important;
    }
    .stApp div.st-key-v5511_gemini_results h2,
    .stApp div.st-key-v5511_plantnet_results h2 {font-size:1.65rem !important;line-height:1.25 !important;}
    .stApp div.st-key-v5511_gemini_results h3,
    .stApp div.st-key-v5511_plantnet_results h3 {font-size:1.25rem !important;line-height:1.35 !important;}
    @media (max-width:640px) {
        div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {
            gap:1rem !important;row-gap:1rem !important;
        }
        div.st-key-v5512_photo_panel,div.st-key-v5512_gemini_panel,div.st-key-v5512_plantnet_panel {
            min-height:0 !important;height:auto !important;padding:1rem !important;margin:0 0 .2rem 0 !important;
        }
        div.st-key-v5512_photo_panel [data-testid="stImage"] img {
            width:auto !important;max-width:100% !important;max-height:340px !important;object-fit:contain !important;
        }
        .stApp div.st-key-v5511_gemini_results h2,.stApp div.st-key-v5511_plantnet_results h2 {font-size:1.55rem !important;}
        .stApp div.st-key-v5511_gemini_results h3,.stApp div.st-key-v5511_plantnet_results h3 {font-size:1.2rem !important;}
    }
    /* V5.5.21: center mobile alert content vertically and horizontally. */
    @media (max-width: 640px) {
        .stApp div[data-testid="stAlert"] > div[data-testid="stAlertContainer"] {
            display:flex !important; align-items:center !important; justify-content:center !important;
            min-height:3.25rem !important; padding:0.7rem 0.85rem !important; box-sizing:border-box !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentInfo"],
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentSuccess"],
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentWarning"],
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentError"] {
            display:flex !important; align-items:center !important; justify-content:center !important;
            width:100% !important; min-width:0 !important; text-align:center !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentInfo"] p,
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentSuccess"] p,
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentWarning"] p,
        .stApp div[data-testid="stAlert"] [data-testid="stAlertContentError"] p {
            width:100% !important; margin:0 !important; text-align:center !important;
            line-height:1.45 !important; overflow-wrap:anywhere !important;
        }
    }
    /* Center the compact photo shown above provider-specific results. */
    div.st-key-v5523_result_photo_compact {
        display:flex !important;
        flex-direction:column !important;
        align-items:center !important;
        justify-content:center !important;
        width:100% !important;
        text-align:center !important;
    }
    div.st-key-v5523_result_photo_compact [data-testid="stImage"] {
        display:flex !important;
        flex-direction:column !important;
        align-items:center !important;
        justify-content:center !important;
        width:100% !important;
        text-align:center !important;
    }
    div.st-key-v5523_result_photo_compact [data-testid="stImage"] img {
        display:block !important;
        margin-left:auto !important;
        margin-right:auto !important;
        max-width:100% !important;
        height:auto !important;
    }
    /* V5.5.37: photo and provider actions are independent, borderless elements. */
    div.st-key-v5524_upload_layout > div[data-testid="stHorizontalBlock"] {
        align-items:center !important;
        gap:1.5rem !important;
    }
    div.st-key-v5524_upload_layout [data-testid="column"] {
        min-width:0 !important;
        padding:0 !important;
    }
    div.st-key-v5524_upload_layout [data-testid="stImage"] {
        display:flex !important;
        align-items:center !important;
        justify-content:center !important;
        width:100% !important;
        text-align:center !important;
    }
    div.st-key-v5524_upload_layout [data-testid="stImage"] img {
        display:block !important;
        width:auto !important;
        max-width:100% !important;
        max-height:340px !important;
        object-fit:contain !important;
        object-position:center center !important;
        margin:0 auto !important;
    }
    div.st-key-v5524_upload_layout [data-testid="stButton"] {
        width:100% !important;
        margin:0.45rem 0 !important;
        padding:0 !important;
    }
    div.st-key-v5524_upload_layout [data-testid="stButton"] button {
        min-height:3rem !important;
    }
    @media (max-width:640px) {
        div.st-key-v5524_upload_layout > div[data-testid="stHorizontalBlock"] {
            flex-direction:column !important;
            align-items:stretch !important;
            gap:0.8rem !important;
            row-gap:0.8rem !important;
        }
        div.st-key-v5524_upload_layout [data-testid="column"] {
            box-sizing:border-box !important;
            flex:0 0 100% !important;
            width:100% !important;
            max-width:100% !important;
        }
        div.st-key-v5524_upload_layout [data-testid="stImage"] img {
            max-height:340px !important;
            width:auto !important;
        }
    }

    /* V5.5.36: let mobile warning/disclaimer boxes grow with their text. */
    @media (max-width:640px) {
        .stApp div[data-testid="stAlert"] > div[data-testid="stAlertContainer"],
        .stApp div[data-testid="stAlertContainer"] {
            height:auto !important; min-height:0 !important; max-height:none !important;
            overflow:visible !important; box-sizing:border-box !important;
            padding:0.85rem 1rem !important; align-items:center !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid^="stAlertContent"] {
            min-height:0 !important; height:auto !important; max-height:none !important;
            overflow:visible !important; align-items:center !important;
            justify-content:center !important; text-align:center !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid^="stAlertContent"] p {
            margin:0 !important; padding:0.15rem 0 !important;
            line-height:1.5 !important; white-space:normal !important;
            overflow-wrap:anywhere !important; text-align:center !important;
        }
    }

    /* V5.5.38: compact upload-photo/action spacing and match main-branch alert sizing. */
    @media (max-width: 640px) {
        div.st-key-v5524_upload_layout > div[data-testid="stHorizontalBlock"] {
            gap: 0.55rem !important;
            row-gap: 0.55rem !important;
        }
        div.st-key-v5524_upload_layout [data-testid="stImage"] figcaption {
            text-align: center !important;
            margin-top: 0.35rem !important;
            font-size: 0.95rem !important;
            line-height: 1.35 !important;
        }

        /* Match the compact, readable alert treatment used by the main branch. */
        .stApp div[data-testid="stAlert"] {
            background: #E5F0DE !important;
            border: 1px solid #72A85A !important;
            border-left: 5px solid #347A45 !important;
            border-radius: 14px !important;
            color: #1F3025 !important;
            padding: 0.5rem 0.7rem !important;
            box-sizing: border-box !important;
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
        }
        .stApp div[data-testid="stAlert"] > div[data-testid="stAlertContainer"] {
            background: transparent !important;
            border: 0 !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
            box-sizing: border-box !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid^="stAlertContent"] {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            min-height: 0 !important;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            text-align: center !important;
        }
        .stApp div[data-testid="stAlert"] [data-testid^="stAlertContent"] p {
            color: #1F3025 !important;
            font-size: 1rem !important;
            line-height: 1.4 !important;
            margin: 0 !important;
            padding: 0 !important;
            white-space: normal !important;
            overflow-wrap: anywhere !important;
            text-align: center !important;
        }

        /* Keep only the result's uploaded-photo preview smaller on phones. */
        div.st-key-v5523_result_photo_compact [data-testid="stImage"] {
            display: flex !important;
            flex-direction: column !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            margin-left: auto !important;
            margin-right: auto !important;
        }
        div.st-key-v5523_result_photo_compact [data-testid="stImage"] img {
            display: block !important;
            width: 100% !important;
            max-width: 260px !important;
            height: auto !important;
            max-height: 260px !important;
            object-fit: contain !important;
            margin: 0 auto !important;
        }
        div.st-key-v5523_result_photo_compact [data-testid="stImage"] figcaption {
            width: 100% !important;
            max-width: 260px !important;
            text-align: center !important;
            margin-left: auto !important;
            margin-right: auto !important;
        }
    }

</style>
    """,
    unsafe_allow_html=True
)



if "language" not in st.session_state:
    st.session_state.language = "English"


# Provider-specific visual system. Keep this shared by the combined reference
# app and the two dedicated deployments without changing provider logic.
st.markdown("""
<style>
:root { --pe-forest:#245B38; --pe-soft:#EAF3E3; --pe-ink:#1F3025; --pe-border:#C9D9C0; }
.stApp { color:var(--pe-ink) !important; }
.stApp [data-testid="stFileUploader"] {
    border:1.5px dashed #79A66A !important; border-radius:16px !important;
    background:#F6FAF2 !important; padding:.85rem !important;
}
.stApp [data-testid="stFileUploader"] section { border:0 !important; background:transparent !important; }
.stApp div.stButton > button, .stApp div[data-testid="stDownloadButton"] button {
    min-height:2.9rem !important; border-radius:12px !important; font-weight:650 !important;
}
.stApp div.stButton > button:focus-visible, .stApp div[data-testid="stDownloadButton"] button:focus-visible {
    outline:3px solid #A66B18 !important; outline-offset:3px !important;
}
.stApp div.stButton > button[kind="primary"] {
    background:#28643B !important; border:1px solid #28643B !important; color:#FFFFFF !important;
}
.stApp div.stButton > button[kind="primary"]:hover { background:#1F512F !important; border-color:#1F512F !important; }
.stApp div[data-testid="stExpander"] {
    border:1px solid var(--pe-border) !important; border-radius:13px !important;
    background:rgba(255,255,255,.94) !important; overflow:hidden !important;
}
.stApp div[data-testid="stExpander"] summary { color:#294C32 !important; font-weight:650 !important; }
.stApp div[data-testid="stExpander"] summary:hover,
.stApp div[data-testid="stExpander"] summary:focus-visible { color:#754B18 !important; }
.stApp div.st-key-pe_provider_hero {
    border:1px solid #BFD4B4 !important; border-radius:20px !important;
    background:linear-gradient(125deg,#EDF6E8 0%,#FFFCF5 72%) !important;
    padding:1.15rem 1.25rem !important; margin:.55rem 0 1rem !important;
    box-shadow:0 5px 18px rgba(36,91,56,.07) !important;
}
.stApp div.st-key-pe_provider_hero h2 {
    color:#214E31 !important; font-size:clamp(1.35rem,2.4vw,1.85rem) !important;
    line-height:1.25 !important; margin:0 0 .35rem !important;
}
.stApp div.st-key-pe_provider_hero p { color:#354A39 !important; margin-bottom:.3rem !important; }
.stApp div.st-key-pe_upload_card {
    border:1px solid #C7D9BE !important; border-radius:17px !important;
    background:rgba(255,255,255,.96) !important; padding:.8rem !important;
    margin:.65rem 0 .4rem !important;
    box-shadow:0 3px 12px rgba(36,91,56,.045) !important;
}
.stApp div.st-key-pe_upload_card [data-testid="stFileUploader"] {
    background:#F6FAF2 !important; border:1.5px dashed #79A66A !important;
    border-radius:14px !important; padding:.75rem !important;
}
.stApp [data-testid="stSidebar"] { border-right:1px solid #D4E0CD !important; }
.stApp [data-testid="stSidebar"] h2, .stApp [data-testid="stSidebar"] h3 { color:#245B38 !important; }
.stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] {
    border:1px solid #C7D9BE !important; border-radius:16px !important;
    box-shadow:0 3px 12px rgba(36,91,56,.055) !important;
}
.stApp div.st-key-v5519_simple_view_content { border-color:#C7D9BE !important; border-radius:16px !important; }
@media (min-width:900px) {
    .stApp div.st-key-v5524_upload_layout [data-testid="stImage"] img {
        max-width:min(100%,300px) !important; max-height:300px !important; object-fit:contain !important;
    }
}
@media (max-width:640px) {
    .stApp div.st-key-pe_provider_hero { padding:.9rem !important; border-radius:15px !important; }
    .stApp div.st-key-pe_provider_hero h2 { font-size:1.28rem !important; }
}
</style>
""", unsafe_allow_html=True)



st.markdown(
    '<div class="v5522-app-title">'
    + (
        ("🌿 தாவர ஆராய்ச்சி AI — Pl@ntNet" if _APP_PROVIDER_MODE == "plantnet" else "🌿 தாவர ஆராய்ச்சி AI — Gemini Research" if _APP_PROVIDER_MODE == "gemini" else "🌿 தாவர ஆராய்ச்சி AI")
        if st.session_state.language == "தமிழ்"
        else ("🌿 Plant Explorer — Pl@ntNet" if _APP_PROVIDER_MODE == "plantnet" else "🌿 Plant Explorer AI — Gemini Research" if _APP_PROVIDER_MODE == "gemini" else "🌿 Plant Explorer AI")
    )
    + '</div>',
    unsafe_allow_html=True
)

st.markdown(
    '<div style="margin-bottom:0.25rem;">'
    '🌐 <span style="font-size:1.05rem;font-weight:600;">Language</span>'
    ' / <span>மொழி</span></div>',
    unsafe_allow_html=True
)

language = st.radio(
    "Language / மொழி",
    ["English", "தமிழ்"],
    horizontal=True,
    key="language",
    label_visibility="collapsed"
)

if _APP_PROVIDER_MODE in {"plantnet", "gemini"}:
    with st.container(border=True, key="pe_provider_hero"):
        if _APP_PROVIDER_MODE == "plantnet":
            st.markdown("## 📷 Pl@ntNet Plant Identification" if st.session_state.language == "English" else "## 📷 Pl@ntNet தாவர அடையாளம்")
            st.write("Photo-based identification with up to three ranked plant suggestions." if st.session_state.language == "English" else "புகைப்படத்தின் அடிப்படையில் அதிகபட்சம் மூன்று வரிசைப்படுத்தப்பட்ட தாவரப் பரிந்துரைகள்.")
            st.caption("Ranked suggestions · Scientific names · Reference photos with attribution" if st.session_state.language == "English" else "வரிசைப்படுத்தப்பட்ட பரிந்துரைகள் · அறிவியல் பெயர்கள் · உரிய ஆதாரத்துடன் குறிப்பு படங்கள்")
        else:
            st.markdown("## 🌿 Gemini Research Edition" if st.session_state.language == "English" else "## 🌿 Gemini அறிவியல் ஆராய்ச்சி பதிப்பு")
            st.write("Explore botanical characteristics, habitat, taxonomy and scientific literature from a plant photo." if st.session_state.language == "English" else "தாவரப் புகைப்படத்தின் மூலம் தாவரவியல் பண்புகள், வாழிடம், வகைப்பாடு மற்றும் அறிவியல் ஆய்வுகளை ஆராயுங்கள்.")
            st.caption("AI-assisted research · Botanical context · Taxonomy checks · Research references" if st.session_state.language == "English" else "AI உதவியுடன் ஆராய்ச்சி · தாவரவியல் தகவல்கள் · வகைப்பாடு சரிபார்ப்பு · ஆய்வுக் குறிப்புகள்")


if _APP_PROVIDER_MODE == "gemini":
    with st.sidebar:
        st.markdown("## 🌿 Plant Explorer AI")
        st.caption("Gemini Research Edition" if language == "English" else "Gemini அறிவியல் ஆராய்ச்சி பதிப்பு")
        st.divider()
        st.markdown("### Research workspace" if language == "English" else "ஆராய்ச்சி பகுதி")
        st.markdown(
            "- Upload a plant photo\n- Review AI-generated botanical information\n- Check taxonomy and cited research"
            if language == "English"
            else "- தாவரப் புகைப்படத்தைப் பதிவேற்றவும்\n- AI வழங்கும் தாவரவியல் தகவல்களைப் பார்க்கவும்\n- வகைப்பாடு மற்றும் ஆய்வுக் குறிப்புகளைச் சரிபார்க்கவும்"
        )
        st.divider()
        st.caption(
            "No account or saved-history feature is active in this preview."
            if language == "English"
            else "இந்த முன்னோட்டத்தில் கணக்கு அல்லது சேமித்த வரலாறு வசதி இல்லை."
        )
        st.caption(
            "Educational information only. Verify important findings with a qualified botanist."
            if language == "English"
            else "கல்வித் தகவல்களுக்கு மட்டும். முக்கிய முடிவுகளைத் தகுதியான தாவரவியல் நிபுணரிடம் சரிபார்க்கவும்."
        )

st.markdown(
    '<div class="v5534-language-prompt">🌐 Discover in English. '
    '<span class="v5534-tamil-prompt">தமிழில் ஆராயுங்கள்.</span></div>',
    unsafe_allow_html=True
)

if language == "English":
    st.markdown('<div class="v5534-english-mode"></div>', unsafe_allow_html=True)

if language == "தமிழ்":
    st.markdown(
        """
        <div class="v5533-tamil-mode"></div>
        <style>
        body:has(.v5533-tamil-mode) .stApp p,
        body:has(.v5533-tamil-mode) .stApp li,
        body:has(.v5533-tamil-mode) .stApp small,
        body:has(.v5533-tamil-mode) .stApp label,
        body:has(.v5533-tamil-mode) .stApp figcaption,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stCaptionContainer"],
        body:has(.v5533-tamil-mode) .stApp [data-testid="stCaptionContainer"] *,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stWidgetLabel"],
        body:has(.v5533-tamil-mode) .stApp [data-testid="stMarkdownContainer"] p,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stMarkdownContainer"] li,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stAlert"] p,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stAlert"] span:not([class*="material"]),
        body:has(.v5533-tamil-mode) .stApp [data-testid="stExpander"] summary,
        body:has(.v5533-tamil-mode) .stApp [data-testid="stExpander"] summary span:not([class*="material"]),
        body:has(.v5533-tamil-mode) .stApp div.stButton > button,
        body:has(.v5533-tamil-mode) .stApp div.stButton > button span:not([class*="material"]),
        body:has(.v5533-tamil-mode) .stApp div[data-testid="stDownloadButton"] button,
        body:has(.v5533-tamil-mode) .stApp div[data-testid="stDownloadButton"] button span:not([class*="material"]),
        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_gemini_panel p,
        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_plantnet_panel p,
        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_gemini_panel [data-testid="stCaptionContainer"],
        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_plantnet_panel [data-testid="stCaptionContainer"] {
            font-size: 1rem !important;
            line-height: 1.5 !important;
        }

        body:has(.v5533-tamil-mode) .stApp div.st-key-v5512_photo_panel h3 {
            font-size: 1.08rem !important;
            line-height: 1.3 !important;
        }

        </style>
        """,
        unsafe_allow_html=True
    )

if language == "English":
    st.markdown(
        """
        <style>
        .stApp p,
        .stApp li,
        .stApp small,
        .stApp [data-testid="stCaptionContainer"] *,
        .stApp [data-testid="stWidgetLabel"],
        .stApp [data-testid="stMarkdownContainer"] p {
            font-size: 1.05rem !important;
            line-height: 1.55 !important;
        }
        </style>
        """,
        unsafe_allow_html=True
    )

if language == "தமிழ்":
    if _APP_PROVIDER_MODE == "combined":
        st.caption("உங்களைச் சுற்றியுள்ள தாவரங்களை அறிந்துகொள்ளுங்கள். தாவரப் புகைப்படத்தைப் பதிவேற்றவும்.")
    st.caption(
        "📱 கைப்பேசியில் புகைப்படத்தைத் தேர்ந்தெடுக்கும்போது Camera வசதி இருந்தால் அதை பயன்படுத்தலாம்."
    )
else:
    with st.container(key="v5513_english_intro"):
        if _APP_PROVIDER_MODE == "combined":
            st.caption("Discover plants around you. Upload a photograph to explore the plant.")
        st.caption(
            "📱 On mobile, choose Camera from the photo picker if your device offers that option."
        )

st.divider()


@st.cache_resource
def get_client():
    """Create Gemini client from environment or Streamlit-managed secrets."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        try:
            api_key = st.secrets.get("GEMINI_API_KEY", "")
            api_key = api_key.strip() if isinstance(api_key, str) else ""
        except Exception:
            api_key = ""

    if not isinstance(api_key, str) or not api_key.strip():
        raise RuntimeError("Gemini API key is not configured.")

    return genai.Client(
        api_key=api_key.strip(),
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(
                attempts=2,
                initial_delay=1.0,
                max_delay=2.0,
                exp_base=2.0,
                jitter=0.2,
                http_status_codes=list(range(500, 600)),
            )
        ),
    )




# V5.3: Lazy, cached Paar English-to-Tamil translator.
# The model is downloaded from its official Hugging Face repository
# only when a Tamil PlantNet result needs English-to-Tamil display translation.

@st.cache_resource
def _v53_load_paar_runtime():
    from huggingface_hub import snapshot_download
    from pathlib import Path

    model_snapshot = snapshot_download(
        repo_id="udgamlabs/Paar-en-ta",
        revision="c04e161",  # Verified Hugging Face model revision; avoid floating main.
        allow_patterns=["config.json", "ct2-int8/*"]
    )

    return load_paar(
        Path(model_snapshot) / "ct2-int8"
    )


def _v55_paar_tamil_display(text_value):
    """Translate short English display text locally; cache only successful output."""
    if not isinstance(text_value, str) or not text_value.strip():
        return text_value if isinstance(text_value, str) else ""
    original = text_value.strip()
    if len(original) > 600:
        return original

    translation_cache = st.session_state.setdefault(
        "_v55_paar_tamil_display_cache", {}
    )
    if original in translation_cache:
        return translation_cache[original]

    try:
        tokenizer, translator = _v53_load_paar_runtime()
        translated = translate_short_text(
            original, tokenizer, translator,
            max_characters=600, max_sentences=8
        )
        translated_text = translated.get("text", "").strip()
        has_tamil_script = bool(re.search(r"[\u0B80-\u0BFF]", translated_text))
        has_unknown_tokens = "⁇" in translated_text or "<unk>" in translated_text.lower()
        if (
            translated.get("status") == "translated"
            and translated_text
            and has_tamil_script
            and not has_unknown_tokens
        ):
            if len(translation_cache) >= 100:
                translation_cache.clear()
            translation_cache[original] = translated_text
            return translated_text
    except Exception:
        pass
    # Do not cache failures: a later rerun may succeed after a transient model download issue.
    return original


# GEMINI RESPONSE VALIDATION

EXPECTED_FIELDS = [
    "common_name", "scientific_name", "plant_family",
    "plant_type", "identification", "quick_facts",
    "characteristics", "habitat", "ecological_importance",
    "documented_uses", "medicinal_importance", "food_uses",
    "edibility", "toxicity", "toxic_parts", "safety",
    "evidence_quality", "scientific_references", "limitations"
]

TEXT_FIELDS = [
    "common_name", "scientific_name", "plant_family",
    "plant_type", "identification"
]

LIST_FIELDS = ["quick_facts", "scientific_references"]


def clean_tamil_generated_text(value):
    """Remove obvious tokenizer/script artefacts without altering botanical names."""
    if not isinstance(value, str):
        return value

    value = re.sub(
        r"<\s*(?:bos|eos|pad|unk|s|/s)\s*>\s*\d*",
        "",
        value,
        flags=re.IGNORECASE,
    )
    # The observed Devanagari-Pa substitution maps unambiguously to Tamil ப.
    value = value.replace("प", "ப")
    value = re.sub(r"[\u0900-\u097F]", "", value)

    # Remove one stray Latin character embedded within a Tamil word only.
    value = re.sub(
        r"(?<=[\u0B80-\u0BFF])[A-Za-z](?=[\u0B80-\u0BFF])",
        "",
        value,
    )
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()


def validate_plant_result(data, output_language="English"):

    if not isinstance(data, dict) or not data:
        raise ValueError("AI response must be a non-empty JSON object.")

    result = {}

    for field in EXPECTED_FIELDS:

        value = data.get(field)

        if field in TEXT_FIELDS:

            if isinstance(value, str) and value.strip():
                result[field] = value.strip()
            else:
                result[field] = "Information unavailable."

        elif field in LIST_FIELDS:

            if isinstance(value, list):
                result[field] = [
                    item.strip()
                    for item in value
                    if isinstance(item, str) and item.strip()
                ]
            else:
                result[field] = []

        else:

            if isinstance(value, (str, list)):
                result[field] = value
            else:
                result[field] = "Information unavailable."

    result["quick_facts"] = result["quick_facts"][:3]

    if output_language == "Tamil":
        # Preserve Latin botanical identifiers and exact reference titles.
        protected_fields = {"scientific_name", "plant_family", "scientific_references"}

        def clean_nested_text(value):
            if isinstance(value, str):
                return clean_tamil_generated_text(value)
            if isinstance(value, list):
                return [clean_nested_text(item) for item in value]
            if isinstance(value, dict):
                return {key: clean_nested_text(item) for key, item in value.items()}
            return value

        for field, value in result.items():
            if field not in protected_fields:
                result[field] = clean_nested_text(value)

    return result


# GEMINI IDENTIFICATION STATUS
# This status is derived from the existing Gemini response; it makes no extra API call.

def get_gemini_identification_status(result):
    """Return a conservative, qualitative status for Gemini's existing plant result."""
    if not isinstance(result, dict):
        return "uncertain"

    def normalise(value):
        return re.sub(r"\s+", " ", value.strip().casefold()) if isinstance(value, str) else ""

    common_name = normalise(result.get("common_name"))
    scientific_name = normalise(result.get("scientific_name"))
    plant_type = normalise(result.get("plant_type"))

    no_plant_markers = {
        "no plant identified",
        "தாவரம் அடையாளம் காணப்படவில்லை",
        "தாவரத்தை அடையாளம் காண முடியவில்லை",
    }
    not_applicable = {"not applicable", "பொருந்தாது"}
    if (
        common_name in no_plant_markers
        or (
            scientific_name in not_applicable
            and plant_type in not_applicable
        )
    ):
        return "not_identified"

    uncertain_markers = {
        "uncertain",
        "unknown",
        "information unavailable.",
        "not available",
        "தெளிவற்றது",
        "உறுதியற்றது",
        "தெரியவில்லை",
    }
    if (
        scientific_name in uncertain_markers
        or common_name in uncertain_markers
        or not scientific_name
        or scientific_name in not_applicable
    ):
        return "uncertain"

    return "preliminary"


def render_gemini_identification_status(result, output_language):
    """Show a concise bilingual status without changing the identification result."""
    status = get_gemini_identification_status(result)

    if output_language == "தமிழ்":
        messages = {
            "preliminary": (
                "அடையாள நிலை: ஆரம்பநிலை அடையாளம்",
                "பதிவேற்றிய புகைப்படத்தின் அடிப்படையில் Gemini AI இந்தத் தாவரத்தைச் சாத்தியமான அடையாளமாகப் பரிந்துரைக்கிறது. இது உறுதிப்படுத்தப்பட்ட தாவரவியல் அடையாளம் அல்ல.",
            ),
            "uncertain": (
                "அடையாள நிலை: உறுதியற்றது",
                "இந்தப் புகைப்படத்தில் உள்ள விவரங்கள் மூலம் தாவரத்தை நம்பகமாக அடையாளம் காண முடியாமல் இருக்கலாம். தெளிவான இலை, பூ அல்லது முழுத் தாவரப் புகைப்படம் உதவக்கூடும்.",
            ),
            "not_identified": (
                "அடையாள நிலை: தாவரம் அடையாளம் காணப்படவில்லை",
                "இந்தப் புகைப்படத்தின் அடிப்படையில் தாவரத்தை அடையாளம் காண முடியவில்லை. தாவரம் தெளிவாகத் தெரியும் மற்றொரு புகைப்படத்தை முயற்சிக்கவும்.",
            ),
        }
    else:
        messages = {
            "preliminary": (
                "Identification status: Preliminary identification",
                "Gemini AI suggests this plant as a possible identification based on the uploaded photograph. This is not a confirmed botanical identification.",
            ),
            "uncertain": (
                "Identification status: Uncertain",
                "The available visual details may not be sufficient for reliable identification. A clearer photo of the leaves, flowers or whole plant may help.",
            ),
            "not_identified": (
                "Identification status: Plant not identified",
                "The plant could not be identified from this photograph. Try another photo in which the plant is clearly visible.",
            ),
        }

    title, message = messages[status]
    if status == "preliminary":
        st.info(f"**{title}**\n\n{message}")
    else:
        st.warning(f"**{title}**\n\n{message}")



# GEMINI IDENTIFICATION


def identify_plant(image, output_language):

    prompt = f"""
    Identify the plant in this photograph.

    IMAGE SUITABILITY AND IDENTIFICATION QUALITY:
    - First determine whether the photograph clearly contains a plant.
    - If no plant is visible, do not invent or guess a plant identity.
    - If the image is blurry, distant, poorly lit or incomplete, clearly explain the limitation.
    - If the photograph shows only a general plant shape, do not claim an exact species.
    - Identify only to the lowest taxonomic level supported by visible evidence.
    - If species identification is uncertain, use "Uncertain" for the scientific name.
    - Never invent a common name, scientific name or plant family.
    - Treat visual identification as preliminary, not confirmed botanical identification.
    - Do not claim that a database has verified the photographed plant.

    If no plant is visible:
    - Set common_name to "No plant identified".
    - Set scientific_name, plant_family and plant_type to "Not applicable".
    - Explain the image issue in identification and limitations.
    - Return an empty list for quick_facts and scientific_references.
    - Do not provide invented plant characteristics, uses or toxicity details.

    Return ONLY valid JSON with these keys:

    common_name
    scientific_name
    plant_family
    plant_type
    identification
    quick_facts
    characteristics
    habitat
    ecological_importance
    documented_uses
    medicinal_importance
    food_uses
    edibility
    toxicity
    toxic_parts
    safety
    evidence_quality
    scientific_references
    limitations

    Instructions:

    - Write all user-facing text values in {output_language}.
    - When output_language is Tamil, use clear, natural, simple Tamil suitable for the general public.
    - Do not leave explanations, descriptions, quick facts, characteristics, habitat, uses, toxicity, safety, evidence summaries or limitations in English when Tamil is requested.
    - Keep scientific names, Latin botanical family names, author names, exact publication titles, DOI identifiers and URLs unchanged.
    - For common_name in Tamil, use the complete, standard Tamil vernacular name when known; do not shorten, truncate or mix scripts inside a Tamil word. If no reliable Tamil vernacular name is known, retain the source common name rather than inventing one.
    - Keep the JSON keys exactly as provided; translate the values only.
    - Keep identification to 2 short sentences.
    - Give exactly 3 quick facts.
    - Use short bullet points.
    - Do not invent botanical information.
    - State uncertainty when identification is difficult.

    MEDICINAL INFORMATION:
    - Explain documented traditional medicinal uses.
    - Separate traditional uses from proven clinical benefits.
    - Mention plant parts only when supported by evidence.
    - Never claim that a plant cures a disease.

    FOOD AND EDIBILITY:
    - Clearly distinguish between:
      1. Parts traditionally consumed as food.
      2. Plants commonly cultivated or used as food.
      3. Parts with unknown or unverified edibility.

    - Classify edibility as one of:
      Commonly used as food,
      Specific edible parts traditionally documented,
      Not established as a food plant,
      Known toxic or unsafe parts,
      or Insufficient reliable information.

    - Mention the exact plant parts and preparation only when supported by reliable evidence.
    - For every edibility classification, explain which specific plant parts it refers to.
    - Distinguish documented traditional food use from scientifically established food safety.
    - State whether the information comes from traditional knowledge, recognised food references or scientific studies.
    - If only one part is documented as food, explicitly state that other parts are not established as edible.
    - If the edible parts cannot be reliably identified, state that the edible parts are unknown.
    - Never infer that leaves, seeds, fruits, flowers, roots or oils are edible from the plant name alone.
    - Do not classify the entire plant as edible just because one part is consumed.
    - Do not assume traditional use means safe consumption.
    - If evidence is uncertain, clearly state that it is uncertain.
    - Never recommend tasting, preparing or consuming an unidentified plant.

    TOXICITY:
    - Identify documented toxic compounds only when supported by reliable evidence.
    - Mention the specific toxic plant parts.
    - Explain the known harmful effects and symptoms.
    - Distinguish ingestion, skin contact, eye contact and inhalation risks when documented.
    - Mention vulnerable groups, especially children and pets, when reliable evidence supports it.
    - Distinguish documented human poisoning from laboratory or animal studies.
    - Never invent toxic doses, exposure limits or symptoms.
    - Do not assume that a plant is safe at low doses.
    - Do not label an entire plant safe or poisonous without sufficient evidence.
    - If toxicity information is unavailable, clearly state that it is unknown.
    - Use cautious language when scientific evidence is limited.

    EVIDENCE:
    - Classify available evidence into these categories:
      Human clinical or poisoning reports,
      Animal studies,
      Laboratory studies,
      Traditional knowledge,
      or Insufficient reliable evidence.
    - Clearly distinguish human evidence from animal and laboratory findings.
    - Do not present laboratory or animal findings as proven human effects.
    - Explain whether evidence is strong, limited or preliminary.
    - Provide recognised scientific source names when genuinely known.
    - Provide URLs only when genuinely known and relevant.
    - Never invent research papers, authors, citations or URLs.
    - If evidence cannot be verified, clearly state that it is unavailable.
    - Do not treat traditional use as proof of clinical effectiveness.

    SCIENTIFIC REFERENCES:
    - Provide only identifiable and relevant scientific references.
    - Give the exact publication or database entry title when genuinely known.
    - Include the author or responsible organisation when genuinely known.
    - Include the publication year only when genuinely known.
    - State the evidence category and the specific claim supported.
    - Include a URL only when the exact relevant URL is genuinely known.
    - Prefer recognised botanical databases, peer-reviewed publications and government sources.
    - A general organisation name alone is not a sufficient scientific reference.
    - Do not describe a source as verified unless its specific publication or entry is identifiable.
    - Never invent authors, publication titles, publication years, DOI numbers or URLs.
    - Do not use a general source to support a specific toxicity or medicinal claim unless it actually addresses that claim.
    - If no identifiable relevant reference is known, return an empty list.
    - Return references as a list of short text entries.

    SAFETY:
    - Never recommend consuming plants or using them as medicine.
    - A photograph cannot establish whether a plant is safe.
    - Recommend expert verification before any consumption or medicinal use.

    Return JSON only.
    """

    response = get_client().models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=[prompt, image],
        config={
            "max_output_tokens": 2400,
            "response_mime_type": "application/json"
        }
    )

    try:
        parsed_data = json.loads(response.text)
    except (json.JSONDecodeError, TypeError):
        raise ValueError("Gemini returned an invalid or empty JSON response.")

    return validate_plant_result(parsed_data, output_language=output_language)




# PLANTNET BACKUP IDENTIFICATION


# V5.3 local bilingual botanical profile support.
import json as _v53_json
from pathlib import Path as _V53Path

def _v53_load_profiles():
    data_path = _V53Path(__file__).resolve().with_name(
        "plant_profiles_v5_3_draft.json"
    )
    with data_path.open("r", encoding="utf-8") as file:
        return _v53_json.load(file)

def _v53_match_profile(scientific_name, profile_data):
    def normalize(value):
        if not isinstance(value, str):
            return ""
        return " ".join(value.strip().casefold().split())

    profiles_by_name = {
        normalize(item.get("scientific_name")): item
        for item in profile_data.get("profiles", [])
        if isinstance(item, dict) and item.get("scientific_name")
    }

    aliases = profile_data.get("taxonomy_aliases", {})
    normalized_aliases = {
        normalize(alias): accepted
        for alias, accepted in aliases.items()
        if isinstance(alias, str) and isinstance(accepted, str)
    }

    requested_name = normalize(scientific_name)
    canonical_name = normalize(
        normalized_aliases.get(requested_name, scientific_name)
    )
    return profiles_by_name.get(canonical_name)

def identify_with_plantnet(image_bytes, filename, mime_type="image/jpeg", output_language="English"):

    api_key = st.secrets.get("PLANTNET_API_KEY", "")

    if not isinstance(api_key, str) or not api_key.strip():
        raise RuntimeError("PlantNet API key is not configured.")

    endpoint = "https://my-api.plantnet.org/v2/identify/all"

    files = {
        "images": (filename, image_bytes, mime_type)
    }

    # PlantNet language catalogue verification was temporary admin diagnostics.
    # Use its established English response; Tamil names are resolved by the app's
    # curated/GBIF/Gemini display-name hierarchy without an extra API request.
    plantnet_language = "en"

    params = {
        "api-key": api_key.strip(),
        "lang": plantnet_language,
        "nb-results": 3,
        "include-related-images": "true"
    }

    response = requests.post(
        endpoint,
        params=params,
        files=files,
        timeout=(10, 45)
    )

    if response.status_code == 429:
        raise RuntimeError("PlantNet daily quota or rate limit reached.")

    response.raise_for_status()

    try:
        data = response.json()
    except ValueError:
        raise ValueError("PlantNet returned an invalid response.")

    if not isinstance(data, dict):
        raise ValueError("PlantNet response format is invalid.")

    raw_results = data.get("results", [])

    if not isinstance(raw_results, list):
        raise ValueError("PlantNet candidate list is invalid.")

    candidates = []

    for item in raw_results[:3]:

        if not isinstance(item, dict):
            continue

        species = item.get("species")

        if not isinstance(species, dict):
            continue

        scientific_name = species.get("scientificName")

        if not isinstance(scientific_name, str) or not scientific_name.strip():
            scientific_name = species.get("scientificNameWithoutAuthor", "")

        if not isinstance(scientific_name, str) or not scientific_name.strip():
            continue

        raw_names = species.get("commonNames", [])
        common_names = []

        if isinstance(raw_names, list):
            common_names = [
                name.strip()
                for name in raw_names
                if isinstance(name, str) and name.strip()
            ]

        family_data = species.get("family", {})
        family_name = ""

        if isinstance(family_data, dict):
            family_name = family_data.get("scientificName", "")

        if not isinstance(family_name, str):
            family_name = ""

        raw_score = item.get("score")
        confidence = None

        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            if 0 <= raw_score <= 1:
                confidence = float(raw_score)

        profile_match_name = species.get("scientificNameWithoutAuthor", "")
        if not isinstance(profile_match_name, str) or not profile_match_name.strip():
            profile_match_name = scientific_name.strip()
        else:
            profile_match_name = " ".join(profile_match_name.strip().split())

        # PlantNet returns visually similar reference photos only when
        # include-related-images=true. Preserve the original metadata so
        # the UI can show the image and its required contributor/license credit.
        related_images = item.get("images", [])
        if not isinstance(related_images, list):
            related_images = []

        gbif_data = item.get("gbif", {})
        gbif_id = (
            str(gbif_data.get("id", "")).strip()
            if isinstance(gbif_data, dict) else ""
        )

        candidates.append({
            "scientific_name": scientific_name.strip(),
            "profile_match_name": profile_match_name,
            "common_names": common_names,
            "family": family_name.strip(),
            "confidence": confidence,
            "gbif_id": gbif_id,
            "reference_images": related_images[:3]
        })

    if not candidates:
        raise ValueError("PlantNet returned no usable scientific-name candidates.")

    best_match = data.get("bestMatch", "")

    if not isinstance(best_match, str):
        best_match = ""

    return {
        "provider": "PlantNet",
        "best_match": best_match,
        "candidates": candidates,
        "remaining_requests": data.get("remainingIdentificationRequests"),
        "model_version": str(data.get("version", ""))
    }


# GBIF VERIFICATION WITH SYNONYM RESOLUTION

@st.cache_data(ttl=86400, show_spinner=False)
def _v55_cached_gbif_description(taxon_key):
    """Cache GBIF descriptions by taxon key to avoid repeated rerun lookups."""
    if not taxon_key:
        return None
    return fetch_gbif_description(taxon_key)


@st.cache_data(ttl=86400, show_spinner=False)
def verify_plant_name(name):

    url = "https://api.gbif.org/v1/species/match"

    response = requests.get(
        url,
        params={
            "name": name,
            "kingdom": "Plantae"
        },
        timeout=30
    )

    response.raise_for_status()

    match = response.json()

    status = match.get("status")
    confidence = match.get("confidence", 0)
    rank = match.get("rank")

    if rank != "SPECIES" or confidence < 90:
        return {
            "verified": False,
            "reason": "No reliable species-level match."
        }

    if status == "ACCEPTED":

        accepted = match

    elif status == "SYNONYM":

        accepted_key = match.get("acceptedUsageKey")

        if not accepted_key:
            return {
                "verified": False,
                "reason": "Accepted name could not be retrieved."
            }

        accepted_url = (
            f"https://api.gbif.org/v1/species/{accepted_key}"
        )

        accepted_response = requests.get(
            accepted_url,
            timeout=30
        )

        accepted_response.raise_for_status()

        accepted = accepted_response.json()

        if accepted.get("taxonomicStatus") != "ACCEPTED":
            return {
                "verified": False,
                "reason": "Accepted taxonomic record not confirmed."
            }

    else:

        return {
            "verified": False,
            "reason": "Taxonomic status is not accepted."
        }

    return {
        "verified": True,
        "suggested_name": match.get("scientificName"),
        "accepted_name": accepted.get("scientificName"),
        "canonical_name": accepted.get("canonicalName"),
        "taxon_key": accepted.get("key"),
        "family": accepted.get("family"),
        "original_status": status,
        "confidence": confidence
    }


@st.cache_data(ttl=86400, show_spinner=False)
def get_gbif_tamil_vernacular_name(scientific_name):
    """Return a GBIF-recorded Tamil vernacular name when one is available."""
    if not isinstance(scientific_name, str) or not scientific_name.strip():
        return ""

    try:
        match_response = requests.get(
            "https://api.gbif.org/v1/species/match",
            params={"name": scientific_name.strip(), "kingdom": "Plantae"},
            timeout=12,
        )
        match_response.raise_for_status()
        match = match_response.json()

        taxon_key = match.get("acceptedUsageKey") or match.get("usageKey")
        if not taxon_key:
            return ""

        names_response = requests.get(
            f"https://api.gbif.org/v1/species/{taxon_key}/vernacularNames",
            params={"language": "ta"},
            timeout=12,
        )
        names_response.raise_for_status()
        names = names_response.json().get("results", [])

        tamil_names = [
            item.get("vernacularName", "").strip()
            for item in names
            if isinstance(item, dict)
            and isinstance(item.get("vernacularName"), str)
            and item.get("vernacularName", "").strip()
            and re.search(r"[\u0B80-\u0BFF]", item.get("vernacularName", ""))
        ]
        if not tamil_names:
            return ""

        preferred = next(
            (
                item.get("vernacularName", "").strip()
                for item in names
                if isinstance(item, dict)
                and item.get("preferred") is True
                and isinstance(item.get("vernacularName"), str)
                and item.get("vernacularName", "").strip() in tamil_names
            ),
            "",
        )
        return preferred or tamil_names[0]
    except Exception:
        # Common-name lookup is supplementary; never block plant identification.
        return ""


def resolve_tamil_common_name(common_name, scientific_name):
    """Prefer curated/GBIF Tamil names; otherwise preserve a genuine Tamil name."""
    curated_names = {
        "justicia adhatoda": "ஆடாதோடை",
        "adhatoda vasica": "ஆடாதோடை",
        "azadirachta indica": "வேம்பு",
        "ocimum tenuiflorum": "துளசி",
        "ocimum sanctum": "துளசி",
        "aloe vera": "கற்றாழை",
        "mangifera indica": "மாமரம்",
        "moringa oleifera": "முருங்கை",
        "piper betle": "வெற்றிலை",
        "murraya koenigii": "கறிவேப்பிலை",
        "psidium guajava": "கொய்யா",
        "zingiber officinale": "இஞ்சி",
        "citrus limon": "எலுமிச்சை",
        "carica papaya": "பப்பாளி",
        "punica granatum": "மாதுளை",
        "hibiscus rosa-sinensis": "செம்பருத்தி",
        "mentha spicata": "புதினா",
        "tamarindus indica": "புளியமரம்",
    }

    normalized_scientific = " ".join(
        re.sub(r"\*|\(.*?\)", "", str(scientific_name or "")).split()[:2]
    ).lower()

    if normalized_scientific in curated_names:
        return curated_names[normalized_scientific]

    gbif_name = get_gbif_tamil_vernacular_name(scientific_name)
    if gbif_name:
        return gbif_name

    source_name = str(common_name or "").strip()
    if not source_name:
        return "தமிழ்ப் பொதுப்பெயர் கிடைக்கவில்லை"

    # Keep a Tamil name already supplied by Gemini, but remove an English
    # parenthetical alias so the Tamil display remains clean.
    tamil_part = re.sub(r"\s*\([^)]*[A-Za-z][^)]*\)\s*$", "", source_name).strip()
    if re.search(r"[\u0B80-\u0BFF]", tamil_part) and not re.search(r"[A-Za-z]", tamil_part):
        return tamil_part

    # No verified Tamil equivalent: show the source name transparently.
    return f"தமிழ்ப் பெயர் பதிவில் கிடைக்கவில்லை · {source_name}"




# FREE SCIENTIFIC PUBLICATION LOOKUP



def classify_publication(
    record_type,
    title_match,
    abstract_match,
    title=""
):

    record_type = (record_type or "").lower()
    title_lower = (title or "").lower()

    if record_type == "dataset":
        return "Non-journal record (dataset)"

    if record_type == "dissertation":
        return "Academic dissertation"

    if not title_match and abstract_match:
        return "Plant mentioned in abstract"

    if not title_match and not abstract_match:
        return "No direct plant-name match"

    if (
        record_type == "review"
        or re.search(r"\breview\b", title_lower)
        or title_lower.startswith("a review")
    ):
        return "Review publication - subject needs review"

    if record_type == "journal-article":
        return "Journal publication - subject needs review"

    return "Publication type uncertain"



def flag_similar_publication_titles(publications):

    title_groups = {}

    for publication in publications:
        title = publication.get("title", "")
        normalized_title = " ".join(title.lower().split())

        if normalized_title:
            title_groups.setdefault(normalized_title, []).append(publication)

    for group in title_groups.values():
        if len(group) > 1:

            dois = {
                normalize_doi(item.get("doi", ""))
                for item in group
            }

            dois.discard("")

            if len(dois) > 1:
                warning = (
                    "ஒரே தலைப்புடன் வெவ்வேறு DOI எண்கள் உள்ளன. "
                    "கைமுறையாகச் சரிபார்க்கவும்."
                    if language == "தமிழ்"
                    else
                    "Identical title with different DOIs. "
                    "Manual review recommended."
                )
            else:
                warning = (
                    "ஒரே மாதிரியான தலைப்பு இருக்கலாம். "
                    "கைமுறையாகச் சரிபார்க்கவும்."
                    if language == "தமிழ்"
                    else
                    "Possible duplicate title. "
                    "Manual review recommended."
                )

            for item in group:
                item["duplicate_review"] = warning

    return publications


def normalize_doi(doi):

    if not isinstance(doi, str):
        return ""

    doi = doi.strip().lower()

    doi = re.sub(
        r"^https?://(dx\.)?doi\.org/",
        "",
        doi
    )

    doi = doi.strip().rstrip("/")

    if doi in {"", "not listed", "none", "null"}:
        return ""

    if not re.fullmatch(
        r"10\.\d{4,9}/[-A-Za-z0-9._;()/:+%]+",
        doi
    ):
        return ""

    if re.search(r"%(?![0-9a-f]{2})", doi):
        return ""

    return doi


def build_publication_url(source, identifier):

    if source == "PubMed":
        pmid = str(identifier).strip()

        if re.fullmatch(r"\d+", pmid):
            return f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"

        return ""

    if source == "Crossref":
        doi = normalize_doi(identifier)

        if doi:
            return f"https://doi.org/{doi}"

        return ""

    return ""




def is_quality_publication(publication, abstract_match):
    """Conservative filter for complete and relevant publication records."""

    if not isinstance(publication, dict) or not abstract_match:
        return False

    def usable(value):
        text = str(value or "").strip()
        return text.lower() not in {
            "", "not listed", "none", "null", "unknown"
        }

    if not usable(publication.get("title")):
        return False

    if not usable(publication.get("authors")):
        return False

    if not re.fullmatch(
        r"\d{4}", str(publication.get("year", "")).strip()
    ):
        return False

    if not usable(publication.get("journal")):
        return False

    abstract = str(publication.get("abstract", "")).strip()
    if not usable(abstract) or abstract.lower() in {
        "abstract not available",
        "abstract not available."
    }:
        return False

    accepted_categories = {
        "Journal publication - subject needs review",
        "Review publication - subject needs review"
    }

    if publication.get("publication_category") not in accepted_categories:
        return False

    source = publication.get("source")
    if source == "PubMed":
        identifier = str(
            publication.get("publication_id", "")
        ).strip()
        if not re.fullmatch(r"\d+", identifier):
            return False

    elif source == "Crossref":
        if not normalize_doi(publication.get("doi", "")):
            return False

    else:
        return False

    if not is_valid_publication_url(publication.get("url", "")):
        return False

    return True


@st.cache_data(ttl=21600, show_spinner=False)
def search_scientific_publications(scientific_name, max_results=3):

    import xml.etree.ElementTree as ET
    from html import unescape

    publications = []
    errors = []
    sources_checked = []

    if not isinstance(scientific_name, str) or not scientific_name.strip():
        return {
            "publications": [],
            "sources_checked": [],
            "errors": ["A valid scientific name was not provided."]
        }

    name = scientific_name.strip()
    search_name = " ".join(name.lower().split())

    plant_name_pattern = re.compile(
        r"(?<!\w)" +
        re.escape(search_name).replace(r"\ ", r"[\s-]+") +
        r"(?!\w)",
        re.IGNORECASE
    )

    # PUBMED
    try:
        response = requests.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            params={
                "db": "pubmed",
                "term": f'"{name}"[Title/Abstract]',
                "retmax": max_results * 5,
                "retmode": "json"
            },
            timeout=20
        )
        response.raise_for_status()

        ids = response.json().get("esearchresult", {}).get("idlist", [])
        sources_checked.append("PubMed")

        if ids:
            response = requests.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                params={
                    "db": "pubmed",
                    "id": ",".join(ids),
                    "retmode": "xml"
                },
                timeout=25
            )
            response.raise_for_status()

            root = ET.fromstring(response.text)

            for article in root.findall(".//PubmedArticle"):
                pmid = article.findtext(".//PMID", default="")

                title_element = article.find(".//ArticleTitle")
                title = (
                    "".join(title_element.itertext())
                    if title_element is not None else ""
                )

                abstract = " ".join(
                    "".join(element.itertext())
                    for element in article.findall(".//Abstract/AbstractText")
                )

                title_match = bool(plant_name_pattern.search(title))
                abstract_match = bool(plant_name_pattern.search(abstract))

                pub_types = [
                    element.text.lower()
                    for element in article.findall(".//PublicationType")
                    if element.text
                ]

                if "review" in pub_types:
                    record_type = "review"
                elif "dataset" in pub_types:
                    record_type = "dataset"
                elif "journal article" in pub_types:
                    record_type = "journal-article"
                else:
                    record_type = "unknown"

                publication_category = classify_publication(
                    record_type, title_match, abstract_match, title
                )

                if not title_match and not abstract_match:
                    continue

                authors = []
                for author in article.findall(".//Author"):
                    author_name = " ".join(
                        part for part in [
                            author.findtext("ForeName", default=""),
                            author.findtext("LastName", default="")
                        ] if part
                    )
                    if author_name:
                        authors.append(author_name)

                year = article.findtext(
                    ".//PubDate/Year", default="Not listed"
                )

                journal = article.findtext(
                    ".//Journal/Title", default="Not listed"
                )

                doi = "Not listed"
                for identifier in article.findall(".//ArticleId"):
                    if identifier.get("IdType") == "doi":
                        doi = identifier.text or "Not listed"
                        break

                publication = {
                    "title": title,
                    "authors": ", ".join(authors[:5]) or "Not listed",
                    "year": year,
                    "journal": journal,
                    "doi": doi,
                    "abstract": " ".join(abstract.split()) or "Abstract not available.",
                    "url": build_publication_url("PubMed", pmid),
                    "source": "PubMed",
                    "publication_id": pmid,
                    "publication_category": publication_category,
                    "relevance_type": (
                        "Plant name in title"
                        if title_match else "Plant name in abstract"
                    ),
                    "relevance_status": (
                        "The scientific name appears in the publication title. "
                        "This does not establish that the plant is the sole subject."
                        if title_match else
                        "The scientific name appears in the abstract, "
                        "but not in the publication title."
                    ),
                    "claim_support_assessed": False
                }
                if is_quality_publication(publication, abstract_match):
                    publications.append(publication)

    except Exception as error:
        errors.append(f"PubMed lookup unavailable: {type(error).__name__}")

    # CROSSREF
    try:
        response = requests.get(
            "https://api.crossref.org/works",
            params={
                "query.bibliographic": name,
                "rows": max_results * 5
            },
            timeout=20
        )
        response.raise_for_status()

        items = response.json().get("message", {}).get("items", [])
        sources_checked.append("Crossref")

        for item in items:
            titles = item.get("title", [])
            if not titles:
                continue

            title = unescape(
                re.sub(r"<[^>]+>", " ", titles[0])
            )
            title = " ".join(title.split())

            abstract = unescape(
                re.sub(r"<[^>]+>", " ", item.get("abstract", ""))
            )

            title_match = bool(plant_name_pattern.search(title))
            abstract_match = bool(plant_name_pattern.search(abstract))

            record_type = item.get("type", "unknown")
            publication_category = classify_publication(
                record_type, title_match, abstract_match, title
            )

            if not title_match and not abstract_match:
                continue

            authors = []
            for author in item.get("author", [])[:5]:
                author_name = " ".join(
                    part for part in [
                        author.get("given", ""),
                        author.get("family", "")
                    ] if part
                )
                if author_name:
                    authors.append(author_name)

            date_parts = (
                item.get("published-print", {}).get("date-parts")
                or item.get("published-online", {}).get("date-parts")
                or item.get("issued", {}).get("date-parts")
                or []
            )

            year = (
                str(date_parts[0][0])
                if date_parts and date_parts[0]
                else "Not listed"
            )

            if year.strip().lower() in {"none", "null", ""}:
                year = "Not listed"

            normalized_doi = normalize_doi(
                item.get("DOI", "")
            )

            doi = normalized_doi or "Not listed"

            doi_url = (
                f"https://doi.org/{normalized_doi}"
                if normalized_doi else ""
            )

            publication = {
                "title": title,
                "authors": ", ".join(authors) or "Not listed",
                "year": year,
                "journal": item.get("container-title", ["Not listed"])[0],
                "doi": doi,
                "abstract": " ".join(abstract.split()) or "Abstract not available.",
                "url": build_publication_url(
                    "Crossref", normalized_doi
                ),
                "source": "Crossref",
                "publication_id": doi,
                "publication_category": publication_category,
                "relevance_type": (
                    "Plant name in title"
                    if title_match else "Plant name in abstract"
                ),
                "relevance_status": (
                    "The scientific name appears in the publication title. "
                    "This does not establish that the plant is the sole subject."
                    if title_match else
                    "The scientific name appears in the abstract, "
                    "but not in the publication title."
                ),
                "claim_support_assessed": False
            }
            if is_quality_publication(publication, abstract_match):
                publications.append(publication)

    except Exception as error:
        errors.append(f"Crossref lookup unavailable: {type(error).__name__}")

    # REMOVE DUPLICATES USING DOI, THEN A CONSERVATIVE FALLBACK
    unique_publications = []
    seen_dois = set()
    seen_no_doi_keys = set()

    for publication in publications:
        doi = normalize_doi(publication.get("doi", ""))

        if doi:
            if doi in seen_dois:
                continue

            seen_dois.add(doi)

        else:
            normalized_title = " ".join(
                str(publication.get("title", "")).lower().split()
            )
            normalized_year = str(
                publication.get("year", "")
            ).strip()
            normalized_journal = " ".join(
                str(publication.get("journal", "")).lower().split()
            )

            fallback_key = (
                normalized_title,
                normalized_year,
                normalized_journal
            )

            if all(fallback_key) and fallback_key in seen_no_doi_keys:
                continue

            if all(fallback_key):
                seen_no_doi_keys.add(fallback_key)

        unique_publications.append(publication)

    unique_publications = flag_similar_publication_titles(unique_publications)

    # PRIORITIZE PUBLICATION TITLE MATCHES
    unique_publications.sort(
        key=lambda item: (
            item["relevance_type"] != "Plant name in title",
            item["title"].lower()
        )
    )

    return {
        "publications": unique_publications[:max_results],
        "sources_checked": sources_checked,
        "errors": errors
    }




def translate_publication_display_value(value):
    """Translate fixed publication metadata for Tamil display only."""

    if language != "தமிழ்" or not isinstance(value, str):
        return value

    translations = {
        "Academic dissertation": "கல்விசார் ஆய்வேடு",
        "Plant mentioned in abstract": "ஆய்வுச் சுருக்கத்தில் தாவரப் பெயர் குறிப்பிடப்பட்டுள்ளது",
        "No direct plant-name match": "தாவரப் பெயருடன் நேரடிப் பொருத்தம் இல்லை",
        "Review publication - subject needs review": "மதிப்பாய்வு வெளியீடு - உள்ளடக்கத்தைச் சரிபார்க்க வேண்டும்",
        "Journal publication - subject needs review": "ஆய்விதழ் வெளியீடு - உள்ளடக்கத்தைச் சரிபார்க்க வேண்டும்",
        "Publication type uncertain": "வெளியீட்டு வகை உறுதியற்றது",
        "Non-journal record (dataset)": "ஆய்விதழ் அல்லாத பதிவு (தரவுத்தொகுப்பு)",
        "Plant name in title": "தலைப்பில் தாவரப் பெயர் உள்ளது",
        "Plant name in abstract": "ஆய்வுச் சுருக்கத்தில் தாவரப் பெயர் உள்ளது",
        "The scientific name appears in the publication title. This does not establish that the plant is the sole subject.": "அறிவியல் பெயர் வெளியீட்டுத் தலைப்பில் இடம்பெற்றுள்ளது. இதனால் அந்தத் தாவரமே ஆய்வின் ஒரே பொருள் என்று உறுதியாகக் கூற முடியாது.",
        "The scientific name appears in the abstract, but not in the publication title.": "அறிவியல் பெயர் ஆய்வுச் சுருக்கத்தில் இடம்பெற்றுள்ளது; வெளியீட்டுத் தலைப்பில் இடம்பெறவில்லை.",
        "Identical title with different DOIs. Manual review recommended.": "ஒரே தலைப்புடன் வெவ்வேறு DOI எண்கள் உள்ளன. கைமுறையாகச் சரிபார்க்கவும்.",
        "Possible duplicate title. Manual review recommended.": "ஒரே மாதிரியான தலைப்பு இருக்கலாம். கைமுறையாகச் சரிபார்க்கவும்.",
    }

    if value in translations:
        return translations[value]

    error_prefixes = {
        "PubMed lookup unavailable:": "PubMed தேடல் கிடைக்கவில்லை:",
        "Crossref lookup unavailable:": "Crossref தேடல் கிடைக்கவில்லை:",
    }

    for english, tamil in error_prefixes.items():
        if value.startswith(english):
            return tamil + value[len(english):]

    return value


def show_publication_results(data):

    # Treat publication metadata as untrusted optional data. A malformed record
    # must not interrupt the already-rendered Gemini plant analysis.
    if not isinstance(data, dict):
        data = {}

    st.divider()
    st.subheader(
        "📚 அறிவியல் வெளியீடுகள்"
        if language == "தமிழ்"
        else "📚 Scientific Publications"
    )

    st.info(
        "PubMed/Crossref தகவல்கள் மட்டுமே; ஆதார வலிமையும் வெளி இணைப்புகளின் பாதுகாப்பும் தனியாக உறுதி செய்யப்படவில்லை."
        if language == "தமிழ்"
        else
        "PubMed/Crossref metadata only; claim support and external-link safety are not independently verified."
    )

    raw_publications = data.get("publications", [])
    publications = (
        [item for item in raw_publications if isinstance(item, dict)]
        if isinstance(raw_publications, list)
        else []
    )

    sources = data.get("sources_checked", [])
    if isinstance(sources, str):
        sources_text = sources
    elif isinstance(sources, (list, tuple, set)):
        sources_text = ", ".join(
            str(item) for item in sources if item is not None
        )
    else:
        sources_text = ""

    if sources_text:
        st.write(
            "**சரிபார்க்கப்பட்ட ஆதாரங்கள்:**"
            if language == "தமிழ்"
            else "**Sources checked:**",
            sources_text
        )

    if not publications:
        st.info(
            "பொருந்தக்கூடிய வெளியீட்டுப் பதிவுகள் எதுவும் கிடைக்கவில்லை."
            if language == "தமிழ்"
            else "No matching publication records were found."
        )

    for index, publication in enumerate(publications, start=1):

        with st.expander(
            f"{index}. {publication.get('title') or ('தலைப்பு கிடைக்கவில்லை' if language == 'தமிழ்' else 'Title unavailable')}"
        ):

            st.write(
                "**ஆசிரியர்கள்:**" if language == "தமிழ்" else "**Authors:**",
                publication.get(
                    "authors",
                    "பட்டியலிடப்படவில்லை" if language == "தமிழ்" else "Not listed"
                )
            )
            st.write(
                "**ஆண்டு:**" if language == "தமிழ்" else "**Year:**",
                publication.get("year") or (
                    "பட்டியலிடப்படவில்லை" if language == "தமிழ்" else "Not listed"
                )
            )
            st.write(
                "**ஆய்விதழ்:**" if language == "தமிழ்" else "**Journal:**",
                publication.get(
                    "journal",
                    "பட்டியலிடப்படவில்லை" if language == "தமிழ்" else "Not listed"
                )
            )
            st.write(
                "**ஆதாரம்:**" if language == "தமிழ்" else "**Source:**",
                publication.get(
                    "source",
                    "பட்டியலிடப்படவில்லை" if language == "தமிழ்" else "Not listed"
                )
            )
            st.write(
                "**வெளியீட்டு வகை:**"
                if language == "தமிழ்"
                else "**Publication category:**",
                translate_publication_display_value(
                    publication.get(
                        "publication_category",
                        "உறுதியற்றது" if language == "தமிழ்" else "Uncertain"
                    )
                )
            )
            st.write(
                "**தாவரப் பெயர் பொருத்தம்:**"
                if language == "தமிழ்"
                else "**Plant-name match:**",
                translate_publication_display_value(
                    publication.get(
                        "relevance_type",
                        "மதிப்பீடு செய்யப்படவில்லை" if language == "தமிழ்" else "Not assessed"
                    )
                )
            )

            st.caption(
                translate_publication_display_value(
                    publication.get("relevance_status", "")
                )
            )

            abstract = publication.get("abstract", "")
            if not isinstance(abstract, str):
                abstract = str(abstract) if abstract is not None else ""

            if abstract and abstract != "Abstract not available.":
                st.write(
                    "**ஆய்வுச் சுருக்கம்:**"
                    if language == "தமிழ்"
                    else "**Research abstract:**"
                )
                with st.container(key=f"v5516_publication_abstract_{index}"):
                    st.write(abstract)
                st.caption(
                    "சுருக்கம் மூன்று வரிகளில் காட்டப்படுகிறது; முழு விவரத்திற்கு அசல் வெளியீட்டைப் பார்க்கவும்."
                    if language == "தமிழ்"
                    else "Abstract is limited to three lines; open the original publication for the full text."
                )
            else:
                st.caption(
                    "ஆய்வுச் சுருக்கம் கிடைக்கவில்லை."
                    if language == "தமிழ்"
                    else "Research abstract not available."
                )

            duplicate_warning = publication.get("duplicate_review")
            if duplicate_warning:
                st.warning(
                    translate_publication_display_value(duplicate_warning)
                )

            url = publication.get("url", "")
            if is_valid_publication_url(url):
                st.markdown(
                    f"[வெளியீட்டுப் பதிவைத் திறக்கவும்]({url})"
                    if language == "தமிழ்"
                    else f"[Open publication record]({url})"
                )
            else:
                st.info(
                    "வெளியீட்டு இணைப்பு கிடைக்கவில்லை அல்லது சரிபார்க்கப்படவில்லை."
                    if language == "தமிழ்"
                    else "Publication link unavailable or not validated."
                )

            if not publication.get("claim_support_assessed", False):
                st.info(
                    (
                        "குறிப்பிட்ட மருத்துவ, உணவுப் பயன்பாடு அல்லது நச்சுத்தன்மைக் கூற்றுகளுக்கான "
                        "ஆதரவு மதிப்பீடு செய்யப்படவில்லை."
                        if language == "தமிழ்"
                        else
                        "Specific medicinal, food or toxicity claim support "
                        "has not been assessed."
                    )
                )

    errors = data.get("errors", [])
    for error in errors:
        st.warning(translate_publication_display_value(error))


def is_valid_publication_url(url):

    if not isinstance(url, str) or not url.strip():
        return False

    try:
        parsed = urlparse(url.strip())

        if parsed.scheme != "https":
            return False

        if parsed.username or parsed.password:
            return False

        if parsed.port not in (None, 443):
            return False

        if parsed.query or parsed.fragment:
            return False

        host = (parsed.hostname or "").lower()
        path = parsed.path

        if host == "pubmed.ncbi.nlm.nih.gov":
            return bool(re.fullmatch(r"/\d+/?", path))

        if host == "doi.org":
            doi = path.lstrip("/")
            return bool(doi and normalize_doi(doi) == doi)

        return False

    except ValueError:
        return False


# DISPLAY HELPER


def translate_fixed_display_value(title, value):

    if language != "தமிழ்" or title == "Scientific References":
        return value

    translations = {
        "Specific edible parts traditionally documented": "பாரம்பரியமாக உணவாகப் பயன்படுத்தப்பட்ட குறிப்பிட்ட தாவரப் பகுதிகள்",
        "Human clinical or poisoning reports": "மனிதர்களில் மருத்துவ அல்லது நச்சுப் பாதிப்பு பதிவுகள்",
        "Not established as a food plant": "உணவுத் தாவரமாக உறுதிப்படுத்தப்படவில்லை",
        "Known toxic or unsafe parts": "நச்சுத்தன்மை அல்லது பாதுகாப்பற்ற தன்மை அறியப்பட்ட பகுதிகள்",
        "Insufficient reliable information": "போதுமான நம்பகமான தகவல்கள் இல்லை",
        "Insufficient reliable evidence": "போதுமான நம்பகமான ஆதாரங்கள் இல்லை",
            " and ": " மற்றும் ",
        "Commonly used as food": "பொதுவாக உணவாகப் பயன்படுத்தப்படுகிறது",
        "Traditional knowledge": "பாரம்பரிய அறிவு",
        "Laboratory studies": "ஆய்வக ஆய்வுகள்",
        "Preliminary laboratory studies": "ஆரம்பநிலை ஆய்வக ஆய்வுகள்",
        "preliminary laboratory studies": "ஆரம்பநிலை ஆய்வக ஆய்வுகள்",
        "Preliminary lab studies": "ஆரம்பநிலை ஆய்வக ஆய்வுகள்",
        "preliminary lab studies": "ஆரம்பநிலை ஆய்வக ஆய்வுகள்",
        "laboratory studies": "ஆய்வக ஆய்வுகள்",
        "traditional knowledge": "பாரம்பரிய அறிவு",
        "animal studies": "விலங்கு ஆய்வுகள்",
        "Animal studies": "விலங்கு ஆய்வுகள்"
    }

    exact_sentences = {
        "Not established as a food plant. Further evidence is needed.":
            "உணவுத் தாவரமாக உறுதிப்படுத்தப்படவில்லை. மேலும் ஆதாரங்கள் தேவை.",
        "Insufficient reliable evidence is available.":
            "போதுமான நம்பகமான ஆதாரங்கள் கிடைக்கவில்லை.",
        "Animal studies and Traditional knowledge":
            "விலங்கு ஆய்வுகள் மற்றும் பாரம்பரிய அறிவு",
    }

    def translate_text(text):
        for english_sentence, tamil_sentence in exact_sentences.items():
            if text.strip().casefold() == english_sentence.casefold():
                return tamil_sentence

        translated = text

        for english, tamil in sorted(
            translations.items(),
            key=lambda item: len(item[0]),
            reverse=True
        ):
            translated = re.sub(re.escape(english), lambda _match: tamil, translated, flags=re.IGNORECASE)

        return translated

    if isinstance(value, str):
        return translate_text(value)

    if isinstance(value, list):
        return [
            translate_text(item) if isinstance(item, str) else item
            for item in value
        ]

    return value




def _v55_find_tamil_font():
    preferred = (
        "/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf",
        "/usr/local/share/fonts/NotoSansTamil-Regular.ttf",
    )
    for path in preferred:
        if os.path.isfile(path):
            return path

    candidates = []
    for pattern in (
        "/usr/share/fonts/**/*Tamil*.ttf",
        "/usr/share/fonts/**/*tamil*.ttf",
        "/usr/local/share/fonts/**/*Tamil*.ttf",
    ):
        candidates.extend(glob.glob(pattern, recursive=True))

    regular = [
        path for path in candidates
        if "regular" in Path(path).name.casefold()
        and "bold" not in Path(path).name.casefold()
    ]
    return sorted(regular or candidates)[0] if candidates else None



def _v55_export_text(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(
            str(item).strip() for item in value
            if isinstance(item, (str, int, float)) and str(item).strip()
        )
    return ""


def _v55_make_plant_png(image_bytes, common_name, scientific_name, facts, safety, language, provider="Gemini"):
    from PIL import ImageDraw, ImageFont
    import os

    is_tamil = language == "தமிழ்"
    tamil_path = _v55_find_tamil_font()
    latin_path = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"

    if not os.path.isfile(latin_path):
        latin_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
    if not os.path.isfile(latin_path):
        raise RuntimeError("English export font is unavailable.")
    if is_tamil and (not tamil_path or not os.path.isfile(tamil_path)):
        raise RuntimeError("Tamil export font is unavailable.")

    layout = ImageFont.Layout.RAQM
    title_size = 54 if is_tamil else 48
    body_size = 33 if is_tamil else 30
    small_size = 27 if is_tamil else 24

    latin_title = ImageFont.truetype(latin_path, title_size, layout_engine=layout)
    latin_body = ImageFont.truetype(latin_path, body_size, layout_engine=layout)
    latin_small = ImageFont.truetype(latin_path, small_size, layout_engine=layout)

    # Load the Tamil font whenever available, even for an English export.
    # A saved result can contain a Tamil common name or mixed-script text.
    if tamil_path and os.path.isfile(tamil_path):
        tamil_title = ImageFont.truetype(tamil_path, title_size, layout_engine=layout)
        tamil_body = ImageFont.truetype(tamil_path, body_size, layout_engine=layout)
        tamil_small = ImageFont.truetype(tamil_path, small_size, layout_engine=layout)
    else:
        tamil_title = tamil_body = tamil_small = None

    width = 1080
    margin = 75
    text_width = width - 2 * margin
    # Use a generous working canvas; the exported card is cropped to the
    # measured content height below, so long text cannot cut off the footer.
    poster = Image.new("RGB", (width, 12000), "#f5f8f1")
    draw = ImageDraw.Draw(poster)
    # Preserve the original white card surface; its final outline is drawn
    # after the content height is measured.
    draw.rounded_rectangle(
        (35, 35, width - 35, poster.height - 35),
        radius=34, fill="white", outline="white", width=1
    )

    def is_tamil_char(char):
        return 0x0B80 <= ord(char) <= 0x0BFF

    def get_runs(text, latin_font, tamil_font):
        runs = []
        current = ""
        current_is_tamil = None
        for char in str(text):
            tamil_char = is_tamil_char(char) and tamil_font is not None
            if current and tamil_char != current_is_tamil:
                runs.append((current, tamil_font if current_is_tamil else latin_font, "ta" if current_is_tamil else "en"))
                current = ""
            current += char
            current_is_tamil = tamil_char
        if current:
            runs.append((current, tamil_font if current_is_tamil else latin_font, "ta" if current_is_tamil else "en"))
        return runs

    def mixed_width(text, latin_font, tamil_font):
        total = 0
        for run, font, script in get_runs(text, latin_font, tamil_font):
            total += font.getlength(run, language=script)
        return total

    def draw_mixed(text, x, y, latin_font, tamil_font, fill):
        cursor = x
        runs = get_runs(text, latin_font, tamil_font)
        if not runs:
            return 0
        max_ascent = max(font.getmetrics()[0] for _, font, _ in runs)
        max_height = max(font.getmetrics()[0] + font.getmetrics()[1] for _, font, _ in runs)
        baseline_y = y + max_ascent
        for run, font, script in runs:
            draw.text((cursor, baseline_y), run, font=font, fill=fill,
                      language=script, anchor="ls")
            cursor += font.getlength(run, language=script)
        return max_height

    def wrap_mixed(value, latin_font, tamil_font, max_width):
        value = str(value or "").replace("\\r", " ").replace("\\n", " ").strip()
        if not value:
            return []
        lines = []
        current = ""
        for word in value.split():
            candidate = word if not current else current + " " + word
            if mixed_width(candidate, latin_font, tamil_font) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                if mixed_width(word, latin_font, tamil_font) <= max_width:
                    current = word
                else:
                    # Split unusually long unbroken tokens instead of clipping the PNG edge.
                    piece = ""
                    for char in word:
                        trial = piece + char
                        if piece and mixed_width(trial, latin_font, tamil_font) > max_width:
                            lines.append(piece)
                            piece = char
                        else:
                            piece = trial
                    current = piece
        if current:
            lines.append(current)
        return lines

    def draw_wrapped(value, x, y, latin_font, tamil_font, fill, max_width, gap=12):
        lines = wrap_mixed(value, latin_font, tamil_font, max_width)
        line_height = max(latin_font.getbbox("Ag")[3], tamil_font.getbbox("அ") [3] if tamil_font else 0) + gap
        for line in lines:
            actual_height = draw_mixed(line, x, y, latin_font, tamil_font, fill)
            y += max(line_height, actual_height + gap)
        return y

    # Minimal botanical identity: no oversized banner, just a quiet brand line.
    export_brand = "தாவர ஆராய்ச்சி AI" if is_tamil else "PLANT EXPLORER AI"
    draw_wrapped(
        export_brand, margin, 62, latin_small, tamil_small,
        "#315B3A", text_width
    )
    draw.line(
        (margin, 105, width - margin, 105),
        fill="#D6E3D1", width=3
    )
    y = 135

    if image_bytes:
        from io import BytesIO
        photo = Image.open(BytesIO(image_bytes)).convert("RGB")
        photo.thumbnail((900, 520))
        poster.paste(photo, ((width - photo.width) // 2, y + 10))
        y += photo.height + 55

    title = common_name or scientific_name or "Plant identification"
    y = draw_wrapped(title, margin, y, latin_title, tamil_title, "#244b2c", text_width, 14)
    if scientific_name:
        y = draw_wrapped(scientific_name, margin, y + 4, latin_small, tamil_small, "#53645a", text_width)

    y += 18
    if provider == "PlantNet":
        for index, fact in enumerate(list(facts or [])[:3], start=1):
            parts = [part.strip() for part in str(fact).split(" | ") if part.strip()]
            rank = parts[0] if parts else (f"பரிந்துரை {index}" if is_tamil else f"Suggestion {index}")
            score = next((p for p in parts if ("மதிப்பெண்:" in p or "Match score:" in p)), "")
            details = [p for p in parts[1:] if p != score]
            card_top = y
            detail_lines = sum(len(wrap_mixed(item, latin_body, tamil_body, text_width - 90)) for item in details)
            score_lines = len(wrap_mixed(score, latin_small, tamil_small, text_width - 90)) if score else 0
            card_height = 34 + (small_size + 15) + detail_lines * (body_size + 13) + score_lines * (small_size + 12) + 24
            draw.rounded_rectangle((margin - 12, card_top, width - margin + 12, card_top + card_height), radius=20, fill="#f3f8f0", outline="#cbdcc6", width=3)
            draw_wrapped(rank, margin + 18, card_top + 18, latin_small, tamil_small, "#315b36", text_width - 36, 10)
            detail_y = card_top + 18 + small_size + 15
            for item in details:
                detail_y = draw_wrapped(item, margin + 18, detail_y, latin_body, tamil_body, "#34463a", text_width - 36, 10)
            if score:
                score_top = card_top + card_height - (len(wrap_mixed(score, latin_small, tamil_small, text_width - 90)) * (small_size + 12)) - 15
                draw.rounded_rectangle((margin + 10, score_top - 5, width - margin - 10, card_top + card_height - 10), radius=12, fill="#e5f1df")
                for line in wrap_mixed(score, latin_small, tamil_small, text_width - 90):
                    draw_mixed(line, margin + 25, score_top, latin_small, tamil_small, "#244b2c")
                    score_top += small_size + 12
            y = card_top + card_height + 18
    else:
        # Match the PDF's numbered botanical information cards for Gemini.
        for index, fact in enumerate(list(facts or [])[:4], start=1):
            fact_text = str(fact or "").strip()
            if not fact_text:
                continue
            fact_lines = wrap_mixed(
                fact_text, latin_body, tamil_body, text_width - 106
            )
            card_height = (
                34 + max(1, len(fact_lines)) * (body_size + 13) + 28
            )
            card_top = y
            draw.rounded_rectangle(
                (margin - 12, card_top, width - margin + 12, card_top + card_height),
                radius=20, fill="#f3f8f0", outline="#cbdcc6", width=3
            )
            # Vertically centre the number badge against the visible text block.
            body_line_height = max(
                latin_body.getmetrics()[0] + latin_body.getmetrics()[1],
                tamil_body.getmetrics()[0] + tamil_body.getmetrics()[1]
                if tamil_body else 0
            ) + 13
            visible_fact_lines = min(len(fact_lines), 3)
            fact_block_height = max(body_line_height, visible_fact_lines * body_line_height)
            badge_height = 54
            badge_top = card_top + 16 + max(0, (fact_block_height - badge_height) / 2)
            badge_top = min(badge_top, card_top + card_height - badge_height - 8)
            draw.rounded_rectangle(
                (margin + 8, badge_top, margin + 66, badge_top + badge_height),
                radius=12, fill="#e2eedb"
            )
            number_line_height = max(
                latin_small.getmetrics()[0] + latin_small.getmetrics()[1],
                tamil_small.getmetrics()[0] + tamil_small.getmetrics()[1]
                if tamil_small else 0
            )
            number_top = badge_top + max(0, (badge_height - number_line_height) / 2)
            draw_wrapped(
                f"{index:02d}", margin + 20, number_top,
                latin_small, tamil_small, "#315b36", 42, 8
            )
            detail_y = card_top + 16
            for line in fact_lines[:3]:
                actual_height = draw_mixed(
                    line, margin + 88, detail_y,
                    latin_body, tamil_body, "#34463a"
                )
                detail_y += max(body_line_height, actual_height + 13)
            y = card_top + card_height + 16

    if not safety:
        safety = ("புகைப்படத்தின் அடிப்படையில் மட்டும் எந்தத் தாவரத்தையும் உண்ணவோ மருந்தாகப் பயன்படுத்தவோ வேண்டாம். அடையாளம் தவறாக இருக்கலாம்." if is_tamil else "Photo identification may be incorrect. Never consume or use a plant based only on an AI identification.")

    safety_lines = wrap_mixed(safety, latin_small, tamil_small, text_width - 55)
    safety_height = max(110, 35 + len(safety_lines) * (small_size + 20) + 25)
    draw.rounded_rectangle((margin - 10, y + 12, width - margin + 10, y + 12 + safety_height), radius=18, fill="#fff3dc", outline="#9a7138", width=2)
    safety_y = y + 38
    for line in safety_lines:
        draw_mixed(line, margin + 12, safety_y, latin_small, tamil_small, "#493313")
        safety_y += small_size + 20

    y += safety_height + 55
    footer = (
        "கல்வி நோக்கத்திற்கான தகவல் - AI அடையாளம் காணுதல் தவறாக இருக்கலாம்"
        if is_tamil else
        "Educational information - AI identification may be incorrect"
    )
    y = draw_wrapped(footer, margin, y, latin_small, tamil_small, "#526456", text_width)

    final_height = max(y + 75, 900)
    # Expand the working image if unusually long content exceeds its initial
    # canvas, then draw the complete border against the final dimensions.
    if final_height > poster.height:
        expanded = Image.new("RGB", (width, final_height), "#f5f8f1")
        expanded.paste(poster, (0, 0))
        poster = expanded
    else:
        poster = poster.crop((0, 0, width, final_height))
    draw = ImageDraw.Draw(poster)
    draw.rounded_rectangle(
        (35, 35, width - 35, final_height - 35),
        radius=34, fill=None, outline="#d6e3d1", width=4
    )
    output = BytesIO()
    poster.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _v55_make_plant_pdf(image_bytes, common_name, scientific_name, facts, safety, language, provider="Gemini"):
    from PIL import ImageDraw, ImageFont
    import os

    is_tamil = language == "தமிழ்"

    tamil_path = _v55_find_tamil_font()
    latin_path = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"

    if not os.path.isfile(latin_path):
        latin_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"

    if not os.path.isfile(latin_path):
        raise RuntimeError("English PDF font is unavailable.")

    if is_tamil and (not tamil_path or not os.path.isfile(tamil_path)):
        raise RuntimeError("Tamil PDF font is unavailable.")

    layout = ImageFont.Layout.RAQM

    def load_font(path, size):
        return ImageFont.truetype(path, size, layout_engine=layout)

    width, height = 1275, 1800
    page = Image.new("RGB", (width, height), "#f5f8f1")
    draw = ImageDraw.Draw(page)

    sizes = {
        "title": 55,
        "name": 43,
        "body": 32,
        "small": 25,
        "heading": 36,
    }

    latin_fonts = {
        key: load_font(latin_path, size)
        for key, size in sizes.items()
    }

    tamil_fonts = (
        {
            key: load_font(tamil_path, size)
            for key, size in sizes.items()
        }
        if tamil_path and os.path.isfile(tamil_path) else None
    )

    def is_tamil_char(char):
        return 0x0B80 <= ord(char) <= 0x0BFF

    def get_runs(text, key):
        runs = []
        current = ""
        current_tamil = None

        for char in str(text):
            use_tamil = is_tamil_char(char) and tamil_fonts is not None
            if current and use_tamil != current_tamil:
                font = tamil_fonts[key] if current_tamil else latin_fonts[key]
                script = "ta" if current_tamil else "en"
                runs.append((current, font, script))
                current = ""

            current += char
            current_tamil = use_tamil

        if current:
            font = tamil_fonts[key] if current_tamil else latin_fonts[key]
            script = "ta" if current_tamil else "en"
            runs.append((current, font, script))

        return runs

    def mixed_width(text, key):
        return sum(
            font.getlength(run, language=script)
            for run, font, script in get_runs(text, key)
        )

    def draw_mixed(text, x, y, key, fill):
        cursor = x
        runs = get_runs(text, key)
        if not runs:
            return 0
        max_ascent = max(font.getmetrics()[0] for _, font, _ in runs)
        max_height = max(font.getmetrics()[0] + font.getmetrics()[1] for _, font, _ in runs)
        baseline_y = y + max_ascent
        for run, font, script in runs:
            draw.text((cursor, baseline_y), run, font=font,
                      fill=fill, language=script, anchor="ls")
            cursor += font.getlength(run, language=script)
        return max_height

    def wrap_mixed(text, key, max_width):
        text = str(text or "").replace("\n", " ").replace("\r", " ").strip()

        if not text:
            return []

        lines = []
        current = ""

        for word in text.split():
            candidate = word if not current else current + " " + word

            if mixed_width(candidate, key) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)

                if mixed_width(word, key) <= max_width:
                    current = word
                else:
                    # Split exceptionally long unbroken words safely.
                    piece = ""
                    for char in word:
                        trial = piece + char
                        if piece and mixed_width(trial, key) > max_width:
                            lines.append(piece)
                            piece = char
                        else:
                            piece = trial
                    current = piece

        if current:
            lines.append(current)

        return lines

    def line_height(key, gap):
        latin_height = latin_fonts[key].getbbox("Ag")[3]
        tamil_height = (
            tamil_fonts[key].getbbox("அ")[3]
            if tamil_fonts is not None else 0
        )
        return max(latin_height, tamil_height) + gap

    def wrapped(text, key, x, y, max_width, fill,
                line_gap=12, max_lines=4):
        lines = wrap_mixed(text, key, max_width)

        for line in lines[:max_lines]:
            actual_height = draw_mixed(line, x, y, key, fill)
            y += max(line_height(key, line_gap), actual_height + line_gap)

        if len(lines) > max_lines:
            draw_mixed("...", x, y, key, fill)
            y += line_height(key, line_gap)

        return y

    margin = 90
    # Minimal botanical identity: no oversized banner, just a quiet brand line.
    export_brand = "தாவர ஆராய்ச்சி AI" if is_tamil else "PLANT EXPLORER AI"
    wrapped(
        export_brand, "small", margin, 62,
        width - 2 * margin, "#315B3A", max_lines=1
    )
    draw.line(
        (margin, 105, width - margin, 105),
        fill="#D6E3D1", width=3
    )
    y = 135

    if image_bytes:
        photo = Image.open(BytesIO(image_bytes)).convert("RGB")
        photo.thumbnail(
            (width - 2 * margin, 500),
            Image.Resampling.LANCZOS
        )
        x = (width - photo.width) // 2
        page.paste(photo, (x, y))
        y += photo.height + 35

    y = wrapped(
        common_name or scientific_name or "Plant identification",
        "title", margin, y, width - 2 * margin,
        "#244b2c", line_gap=10, max_lines=2
    )

    if scientific_name:
        y = wrapped(
            scientific_name, "small",
            margin, y + 8, width - 2 * margin,
            "#53645a", max_lines=2
        )

    y += 22

    heading = ("முக்கியப் பரிந்துரைகள்" if is_tamil else "Ranked suggestions") if provider == "PlantNet" else ("முக்கியத் தகவல்கள்" if is_tamil else "Key information")
    y = wrapped(heading, "heading", margin, y, width - 2 * margin, "#46634a", max_lines=1)
    y += 8

    if provider == "PlantNet":
        for index, fact in enumerate(list(facts or [])[:3], start=1):
            parts = [part.strip() for part in str(fact).split(" | ") if part.strip()]
            rank = parts[0] if parts else (f"பரிந்துரை {index}" if is_tamil else f"Suggestion {index}")
            score = next((p for p in parts if ("மதிப்பெண்:" in p or "Match score:" in p)), "")
            details = [p for p in parts[1:] if p != score]
            card_top = y
            detail_lines = sum(len(wrap_mixed(item, "body", width - 2 * margin - 90)) for item in details)
            score_lines = len(wrap_mixed(score, "small", width - 2 * margin - 90)) if score else 0
            card_height = 30 + line_height("small", 8) + detail_lines * line_height("body", 8) + score_lines * line_height("small", 8) + 30
            draw.rounded_rectangle((margin - 15, card_top, width - margin + 15, card_top + card_height), radius=18, fill="#f3f8f0", outline="#cbdcc6", width=3)
            wrapped(rank, "small", margin + 18, card_top + 15, width - 2 * margin - 36, "#315b36", max_lines=1)
            detail_y = card_top + 15 + line_height("small", 8)
            for item in details:
                detail_y = wrapped(item, "body", margin + 18, detail_y, width - 2 * margin - 36, "#34463a", line_gap=7, max_lines=2)
            if score:
                score_top = card_top + card_height - line_height("small", 8) - 18
                draw.rounded_rectangle((margin + 8, score_top - 5, width - margin - 8, card_top + card_height - 8), radius=12, fill="#e5f1df")
                wrapped(score, "small", margin + 22, score_top, width - 2 * margin - 44, "#244b2c", max_lines=1)
            y = card_top + card_height + 16
    else:
        # Gemini key facts use the same calm botanical card language as
        # PlantNet's ranked suggestions, while retaining the original content.
        for index, fact in enumerate(list(facts or [])[:4], start=1):
            fact_text = str(fact or "").strip()
            if not fact_text:
                continue
            fact_lines = wrap_mixed(fact_text, "body", width - 2 * margin - 92)
            rendered_lines = min(len(fact_lines), 3) + (1 if len(fact_lines) > 3 else 0)
            card_height = 34 + max(1, rendered_lines) * line_height("body", 9) + 28
            card_top = y
            draw.rounded_rectangle(
                (margin - 15, card_top, width - margin + 15, card_top + card_height),
                radius=18, fill="#f3f8f0", outline="#cbdcc6", width=3
            )
            number_label = f"{index:02d}"
            # Vertically centre the number badge against the rendered fact text.
            body_line_height = line_height("body", 9)
            visible_fact_lines = min(len(fact_lines), 3)
            fact_block_height = max(body_line_height, visible_fact_lines * body_line_height)
            badge_height = 54
            badge_top = card_top + 16 + max(0, (fact_block_height - badge_height) / 2)
            badge_top = min(badge_top, card_top + card_height - badge_height - 8)
            draw.rounded_rectangle(
                (margin + 8, badge_top, margin + 66, badge_top + badge_height),
                radius=12, fill="#e2eedb"
            )
            number_line_height = line_height("small", 8)
            number_top = badge_top + max(0, (badge_height - number_line_height) / 2)
            wrapped(
                number_label, "small", margin + 20, number_top,
                42, "#315b36", max_lines=1
            )
            wrapped(
                fact_text, "body", margin + 88, card_top + 16,
                width - 2 * margin - 106, "#34463a",
                line_gap=9, max_lines=3
            )
            y = card_top + card_height + 16

    y += 15

    safety_heading = "பாதுகாப்பு" if is_tamil else "Safety"
    y = wrapped(
        safety_heading, "heading", margin, y,
        width - 2 * margin, "#8a5a20", max_lines=1
    )

    safety_text = safety or (
        "புகைப்பட அடையாளத்தை மட்டும் வைத்து தாவரத்தை உண்ணவோ பயன்படுத்தவோ வேண்டாம்."
        if is_tamil else
        "Do not consume or use a plant based only on photo identification."
    )

    safety_lines = wrap_mixed(safety_text, "body", width - 2 * margin - 55)
    safety_top = y + 8
    safety_line_height = line_height("body", 10)
    safety_box_height = max(
        190, 45 + len(safety_lines) * safety_line_height + 20
    )

    # Extend before drawing the warning so its lower edge cannot be clipped.
    warning_required_height = safety_top + safety_box_height + 220
    if warning_required_height > height:
        expanded_page = Image.new(
            "RGB", (width, warning_required_height), "#f5f8f1"
        )
        expanded_page.paste(page, (0, 0))
        page = expanded_page
        height = warning_required_height
        draw = ImageDraw.Draw(page)

    draw.rounded_rectangle(
        (margin - 15, safety_top,
         width - margin + 15, safety_top + safety_box_height),
        radius=20, fill="#fff3dc"
    )

    safety_y = safety_top + 22
    for line in safety_lines:
        actual_height = draw_mixed(
            line, margin + 10, safety_y, "body", "#684b20"
        )
        safety_y += max(safety_line_height, actual_height + 10)

    if provider == "PlantNet":
        # Match the concise educational footer already used in PlantNet PNG.
        footer = (
            "கல்வி நோக்கத்திற்கான தகவல் - AI அடையாளம் காணுதல் தவறாக இருக்கலாம்"
            if is_tamil else
            "Educational information - AI identification may be incorrect"
        )
    else:
        # Keep the existing, more detailed Gemini PDF disclaimer unchanged.
        footer = (
            "கல்வி நோக்கத்திற்கான தகவல். AI அடையாளம் தவறாக இருக்கலாம். "
            "GBIF வகைப்பாட்டுத் தகவல்கள் பதிவேற்றிய புகைப்படத்தை உறுதிப்படுத்துவதில்லை."
            if is_tamil else
            "Educational information only. AI identification may be incorrect. "
            "GBIF taxonomy records do not verify the uploaded photograph."
        )

    # Keep the disclaimer below the complete safety warning box.
    # Extend the PDF page when the warning or disclaimer needs more room.
    footer_lines = wrap_mixed(
        footer, "small", width - 2 * margin
    )[:3]
    footer_y = safety_top + safety_box_height + 40
    footer_line_step = line_height("small", 8)
    required_height = (
        footer_y + len(footer_lines) * footer_line_step + 100
    )

    if required_height > height:
        expanded_page = Image.new(
            "RGB", (width, required_height), "#f5f8f1"
        )
        expanded_page.paste(page, (0, 0))
        page = expanded_page
        height = required_height
        draw = ImageDraw.Draw(page)

    wrapped(
        footer, "small", margin, footer_y,
        width - 2 * margin, "#68776b",
        line_gap=8, max_lines=3
    )

    # Draw the page border last so it always surrounds the full content.
    draw.rounded_rectangle(
        (35, 35, width - 35, height - 35),
        radius=32, fill=None, outline="#d6e3d1", width=4
    )

    output = BytesIO()
    page.save(output, format="PDF", resolution=150.0)
    return output.getvalue()




def show_section(title, content, icon):

    tamil_titles = {
        "Botanical Characteristics": "தாவரப் பண்புகள்",
        "Habitat and Distribution": "வாழிடம் மற்றும் பரவல்",
        "Ecological Importance": "சூழலியல் முக்கியத்துவம்",
        "Documented Uses": "பதிவுசெய்யப்பட்ட பயன்பாடுகள்",
        "Medicinal Importance": "மருத்துவ முக்கியத்துவம்",
        "Food Uses": "உணவுப் பயன்பாடுகள்",
        "Edibility Classification": "உண்ணத்தகுதி வகைப்பாடு",
        "Toxicity Information": "நச்சுத்தன்மை தகவல்கள்",
        "Toxic Plant Parts": "நச்சுத்தன்மை கொண்ட தாவரப் பகுதிகள்",
        "Evidence Quality": "ஆதாரங்களின் தரம்",
        "Scientific References": "அறிவியல் ஆதாரங்கள்",
        "Safety Information": "பாதுகாப்புத் தகவல்கள்",
        "Identification Limitations": "அடையாளம் காண்பதில் உள்ள வரம்புகள்"
    }

    if isinstance(content, str):
        if not content.strip():
            return

    elif isinstance(content, list):
        content = [
            item for item in content
            if isinstance(item, str) and item.strip()
        ]
        if not content:
            return

    elif content is None:
        return

    elif not content:
        return

    english_titles = {
        "Botanical Characteristics": "Plant features",
        "Habitat and Distribution": "Where it grows",
        "Ecological Importance": "Role in nature",
        "Documented Uses": "Reported uses",
        "Medicinal Importance": "Reported health-related research",
        "Food Uses": "Reported food uses",
        "Edibility Classification": "Food-use information",
        "Toxicity Information": "Toxicity and safety",
        "Toxic Plant Parts": "Parts reported as harmful",
        "Evidence Quality": "How strong is the evidence?",
        "Scientific References": "Research sources",
        "Safety Information": "Safety information",
        "Identification Limitations": "What this photo cannot confirm"
    }

    tamil_public_titles = {
        "Botanical Characteristics": "தாவரத்தின் முக்கியப் பண்புகள்",
        "Habitat and Distribution": "எங்கு வளர்கிறது?",
        "Ecological Importance": "இயற்கையில் இதன் பங்கு",
        "Documented Uses": "பதிவுகளில் குறிப்பிடப்பட்ட பயன்பாடுகள்",
        "Medicinal Importance": "உடல்நலம் தொடர்பான ஆய்வுகள்",
        "Food Uses": "உணவுப் பயன்பாடு பற்றிய பதிவுகள்",
        "Edibility Classification": "உணவுப் பயன்பாடு பற்றிய தகவல்",
        "Toxicity Information": "நச்சுத்தன்மை மற்றும் பாதுகாப்பு",
        "Toxic Plant Parts": "பாதிப்பு ஏற்படுத்தக்கூடிய பகுதிகள்",
        "Evidence Quality": "ஆதாரங்கள் எவ்வளவு உறுதியானவை?",
        "Scientific References": "ஆராய்ச்சி ஆதாரங்கள்",
        "Safety Information": "பாதுகாப்புத் தகவல்கள்",
        "Identification Limitations": "புகைப்படத்தால் உறுதிப்படுத்த முடியாதவை"
    }

    if language == "தமிழ்":
        display_title = tamil_public_titles.get(title, tamil_titles.get(title, title))
    else:
        display_title = english_titles.get(title, title)

    display_content = translate_fixed_display_value(title, content)

    with st.expander(f"{icon} {display_title}"):

        if isinstance(display_content, list):
            for item in display_content:
                st.write("•", item)

        elif isinstance(display_content, str):
            if display_content.strip():
                st.write(display_content)
        else:
            st.write(display_content)


# V5.5 COMPACT PUBLIC INFORMATION CARDS

def render_v55_card(title, content, icon="🌿"):
    if isinstance(content, str):
        if not content.strip():
            return
    elif isinstance(content, list):
        content = [
            item for item in content
            if isinstance(item, str) and item.strip()
        ]
        if not content:
            return
    elif content is None or not content:
        return

    tamil_titles = {
        "Botanical Characteristics": "தாவரத்தின் முக்கியப் பண்புகள்",
        "Habitat and Distribution": "எங்கு வளர்கிறது?",
        "Ecological Importance": "இயற்கையில் இதன் பங்கு",
        "Documented Uses": "பதிவுகளில் குறிப்பிடப்பட்ட பயன்பாடுகள்",
        "Interesting Facts": "சுவாரஸ்யமான தகவல்கள்",
    }

    english_titles = {
        "Botanical Characteristics": "Plant features",
        "Habitat and Distribution": "Where it grows",
        "Ecological Importance": "Role in nature",
        "Documented Uses": "Reported uses",
        "Interesting Facts": "Interesting facts",
    }

    display_title = (
        tamil_titles.get(title, title)
        if language == "தமிழ்"
        else english_titles.get(title, title)
    )

    display_content = translate_fixed_display_value(title, content)

    with st.container(border=True):
        st.markdown(f"**{icon} {display_title}**")

        if isinstance(display_content, list):
            for item in display_content:
                st.markdown(f"- {item}")
        else:
            st.write(display_content)


def render_v55_group(title, entries, icon="🌿", container_key="v5511_gemini_info_group"):
    visible_entries = []

    for section_title, content, section_icon in entries:
        if isinstance(content, str) and content.strip():
            visible_entries.append((section_title, content, section_icon))
        elif isinstance(content, list):
            cleaned = [
                item for item in content
                if isinstance(item, str) and item.strip()
            ]
            if cleaned:
                visible_entries.append((section_title, cleaned, section_icon))

    if not visible_entries:
        return

    tamil_group_titles = {
        "Plant Profile": "தாவர விவரம்",
        "Uses and Safety": "பயன்பாடுகள் மற்றும் பாதுகாப்பு",
        "Scientific Evidence": "அறிவியல் ஆதாரங்கள்",
    }

    english_group_titles = {
        "Plant Profile": "Plant profile",
        "Uses and Safety": "Uses and safety",
        "Scientific Evidence": "Scientific evidence",
    }

    group_title = (
        tamil_group_titles.get(title, title)
        if language == "தமிழ்"
        else english_group_titles.get(title, title)
    )

    tamil_section_titles = {
        "Botanical Characteristics": "தாவரவியல் பண்புகள்",
        "Habitat and Distribution": "வாழிடம் மற்றும் பரவல்",
        "Ecological Importance": "சூழலியல் முக்கியத்துவம்",
        "Documented Uses": "பதிவுசெய்யப்பட்ட பயன்பாடுகள்",
        "Medicinal Importance": "மருத்துவ முக்கியத்துவம்",
        "Food Uses": "உணவுப் பயன்பாடுகள்",
        "Edibility Classification": "உண்ணத்தகுதி வகைப்பாடு",
        "Toxicity Information": "நச்சுத்தன்மைத் தகவல்கள்",
        "Toxic Plant Parts": "நச்சுத்தன்மை கொண்ட தாவரப் பகுதிகள்",
        "Safety Information": "பாதுகாப்புத் தகவல்கள்",
        "Evidence Quality": "ஆதாரங்களின் தரம்",
        "Scientific References": "அறிவியல் மேற்கோள்கள்",
        "Identification Limitations": "அடையாளத்தின் வரம்புகள்",
    }

    with st.container(key=container_key, border=True):
        st.markdown(f"**{icon} {group_title}**")

        for section_title, content, section_icon in visible_entries:
            display_section_title = (
                tamil_section_titles.get(section_title, section_title)
                if language == "தமிழ்"
                else section_title
            )

            st.markdown(f"**{section_icon} {display_section_title}**")
            if isinstance(content, list):
                bullet_items = [
                    item.strip() for item in content
                    if isinstance(item, str) and item.strip()
                ]
            elif isinstance(content, str) and "\n" in content:
                bullet_items = [
                    re.sub(r"^\s*[-•*]\s*", "", item).strip()
                    for item in content.splitlines()
                    if item.strip()
                ]
            else:
                bullet_items = []

            if bullet_items:
                for item in bullet_items:
                    st.markdown(
                        f"- {translate_fixed_display_value(section_title, item)}"
                    )
            else:
                st.write(
                    translate_fixed_display_value(section_title, content)
                )


# IMAGE UPLOAD AND PROVIDER-SPECIFIC RESULT VIEW

def _v55_clear_photo_and_results():
    """Clear the active photo, provider result and related session state."""
    for state_key in (
        "identification_image_bytes", "identification_image_name",
        "identification_image_type", "identification_result",
        "identification_original_common_name", "identification_provider",
        "identification_language", "identification_error",
        "identification_error_provider", "identification_retry_provider",
        "_v55_png_diagnostic", "_v55_paar_tamil_display_cache",
    ):
        st.session_state.pop(state_key, None)
    for state_key in list(st.session_state.keys()):
        if str(state_key).startswith("v55_gbif_details_loaded_"):
            st.session_state.pop(state_key, None)
    st.session_state["v55_upload_widget_version"] = (
        int(st.session_state.get("v55_upload_widget_version", 0)) + 1
    )


def _v55_back_to_upload():
    """Return to provider choice while keeping the selected photo."""
    for state_key in (
        "identification_result", "identification_original_common_name",
        "identification_provider", "identification_language",
        "identification_error", "identification_error_provider",
        "identification_retry_provider", "_v55_png_diagnostic",
    ):
        st.session_state.pop(state_key, None)
    st.session_state["v55_upload_widget_version"] = (
        int(st.session_state.get("v55_upload_widget_version", 0)) + 1
    )


uploaded_file = None
if (
    st.session_state.get("identification_result") is None
    and not st.session_state.get("identification_error")
    and not st.session_state.get("identification_retry_provider")
):
    st.subheader(
        "📷 தாவரப் புகைப்படத்தைத் தேர்ந்தெடுக்கவும்" if language == "தமிழ்"
        else "📷 Choose a plant photo"
    )
    st.caption(
        "JPG அல்லது PNG · அதிகபட்சம் 15 MB" if language == "தமிழ்"
        else "JPG or PNG · Up to 15 MB"
    )

    if _APP_PROVIDER_MODE == "plantnet":
        _privacy_destination_ta, _privacy_destination_en = "Pl@ntNet-க்கு", "Pl@ntNet"
        _privacy_search_ta = "GBIF தேடல்களுக்கு தாவரப் பெயர்/தேடல் உரை மட்டுமே அனுப்பப்படும்; புகைப்படம் அனுப்பப்படாது."
        _privacy_search_en = "GBIF receives plant names/search text only; your photo is not sent to GBIF."
        _privacy_service_ta = "Pl@ntNet தங்களது தனியுரிமை விதிகளின்படி தரவைச் செயலாக்கலாம். [API விதிகள்](https://my.plantnet.org/terms_of_use)."
        _privacy_service_en = "Pl@ntNet may process data under its own privacy terms. [API terms](https://my.plantnet.org/terms_of_use)."
    elif _APP_PROVIDER_MODE == "gemini":
        _privacy_destination_ta, _privacy_destination_en = "Google Gemini-க்கு", "Google Gemini"
        _privacy_search_ta = "GBIF, PubMed, Crossref தேடல்களுக்கு தாவரப் பெயர்/தேடல் உரை மட்டுமே அனுப்பப்படும்; புகைப்படம் அனுப்பப்படாது."
        _privacy_search_en = "GBIF, PubMed and Crossref receive plant names/search text only; your photo is not sent to these services."
        _privacy_service_ta = "Google தங்களது விதிகளின்படி தரவைச் செயலாக்கலாம். [Gemini API விதிகள்](https://ai.google.dev/gemini-api/terms) · [தனியுரிமைக் கொள்கை](https://policies.google.com/privacy)."
        _privacy_service_en = "Google processes data under its applicable terms. [Gemini API terms](https://ai.google.dev/gemini-api/terms) · [Privacy Policy](https://policies.google.com/privacy)."
    else:
        _privacy_destination_ta, _privacy_destination_en = "நீங்கள் தேர்ந்தெடுத்த சேவைக்கு", "your selected provider"
        _privacy_search_ta = "GBIF, PubMed, Crossref தேடல்களுக்கு தாவரப் பெயர்/தேடல் உரை மட்டுமே அனுப்பப்படும்; புகைப்படம் அனுப்பப்படாது."
        _privacy_search_en = "GBIF, PubMed and Crossref receive plant names/search text only; your photo is not sent to these services."
        _privacy_service_ta = "Google மற்றும் Pl@ntNet தங்களது விதிகளின்படி தரவைச் செயலாக்கலாம். [Gemini API விதிகள்](https://ai.google.dev/gemini-api/terms) · [Pl@ntNet API விதிகள்](https://my.plantnet.org/terms_of_use)."
        _privacy_service_en = "Google and Pl@ntNet process data under their applicable terms. [Gemini API terms](https://ai.google.dev/gemini-api/terms) · [Pl@ntNet API terms](https://my.plantnet.org/terms_of_use)."

    st.caption(
        "புகைப்படம் இந்தச் செயலியின் hosting சேவையில் பதிவேற்றப்பட்டு, அடையாளம் காணும் பொத்தானை அழுத்திய பிறகு " + _privacy_destination_ta + " அனுப்பப்படும்."
        if language == "தமிழ்"
        else "Your photo uploads to this app's hosting service and is sent to " + _privacy_destination_en + " when you press Identify."
    )
    with st.expander(
        "🔒 புகைப்படத் தனியுரிமை மற்றும் தரவு பயன்பாடு" if language == "தமிழ்"
        else "🔒 Photo privacy and data handling"
    ):
        if language == "தமிழ்":
            st.markdown(
                "- புகைப்படம் இந்தச் செயலியின் hosting சேவையில் பதிவேற்றப்பட்டு, நீங்கள் அடையாளம் காணும் பொத்தானை அழுத்திய பிறகு " + _privacy_destination_ta + " அனுப்பப்படும்.\n"
                "- " + _privacy_search_ta + "\n"
                "- புகைப்படத்தின் தற்காலிக நகல் தற்போதைய session-ல் முடிவைக் காட்டவும் மீண்டும் முயற்சிக்கவும் வைக்கப்படும். அதை நீக்க “புகைப்படம் மற்றும் முடிவுகளை அழிக்கவும்” என்பதை அழுத்தவும்.\n"
                "- " + _privacy_service_ta + "\n"
                "- தனியுரிமை தொடர்பான கேள்விகளுக்கு: plantexplorerai.team@gmail.com.\n"
                "- முகங்கள், தனிப்பட்ட தகவல்கள் அல்லது ரகசியப் படங்களைப் பதிவேற்ற வேண்டாம். JPG/PNG மட்டும்; அதிகபட்சம் 15 MB; செயலாக்கத்திற்கு முன் படம் சரிபார்க்கப்பட்டு 2048 px வரை சுருக்கப்படலாம்."
            )
        else:
            st.markdown(
                "- Your photo is uploaded to this app's hosting service and, after you press Identify, sent to " + _privacy_destination_en + ".\n"
                "- " + _privacy_search_en + "\n"
                "- A temporary photo copy is kept in your current session to display results and allow retries. Press Clear photo and results to remove it from session state.\n"
                "- " + _privacy_service_en + "\n"
                "- Privacy questions: plantexplorerai.team@gmail.com.\n"
                "- Do not upload faces, personal information or confidential images. JPG/PNG only; maximum 15 MB; the image is validated and may be resized to a maximum side of 2048 px."
            )

    with st.container(border=True, key="pe_upload_card"):
        st.caption(
            "உங்கள் தாவரப் புகைப்படத்தை இங்கே தேர்ந்தெடுக்கவும்." if language == "தமிழ்"
            else "Choose or drop your plant photograph here."
        )
        _upload_widget_version = int(st.session_state.get("v55_upload_widget_version", 0))
        uploaded_file = st.file_uploader(
            "தாவரப் புகைப்படத்தைப் பதிவேற்றவும்" if language == "தமிழ்" else "Upload a plant photograph",
            type=["jpg", "jpeg", "png"],
            key=f"plant_photo_upload_{_upload_widget_version}",
            help=(
                "JPG அல்லது PNG; அதிகபட்சம் 15 MB." if language == "தமிழ்"
                else "JPG or PNG only; maximum file size 15 MB."
            ),
            label_visibility="collapsed",
            max_upload_size=15
        )
    st.button(
        "🗑️ புகைப்படம் மற்றும் முடிவுகளை அழிக்கவும்"
        if language == "தமிழ்"
        else "🗑️ Clear photo and results",
        key="v55_clear_photo_results",
        on_click=_v55_clear_photo_and_results,
        width="stretch"
    )



else:
    st.button(
        "← பதிவேற்றத்திற்குத் திரும்பு" if language == "தமிழ்" else "← Back to Upload",
        key="v55_back_to_upload",
        on_click=_v55_back_to_upload,
        width="stretch"
    )
    st.button(
        "🗑️ புகைப்படம் மற்றும் முடிவுகளை அழிக்கவும்"
        if language == "தமிழ்" else "🗑️ Clear photo and results",
        key="v55_clear_photo_results_result",
        on_click=_v55_clear_photo_and_results,
        width="stretch"
    )


def render_botanical_welcome_card():
    # Keep Tamil typography unchanged; match English body text to the intro size.
    if language == "தமிழ்":
        welcome_message = "👆 இந்தத் தாவரம் என்னவென்று தெரிந்துகொள்ள ஆர்வமா?"
        welcome_content = (
            f'<span style="color:#1F3025 !important;">{welcome_message}'
            '<br class="v5514-welcome-desktop-break">கண்டறியலாம்!</span>'
        )
        welcome_font_size = "1rem"
    else:
        welcome_content = (
            '<span style="color:#1F3025 !important;">'
            "👆 Curious about this plant?"
            '<br class="v5514-welcome-mobile-break">'
            " Let's discover it!</span>"
        )
        welcome_font_size = "1.05rem"

    st.markdown(
        re.sub(r"(?m)^ {8}", "", f"""
        <style>
            .v5514-welcome-mobile-break {{ display: none; }}
            .v5514-welcome-desktop-break {{ display: block; }}
            @media (max-width: 640px) {{
                .v5514-welcome-mobile-break {{ display: inline; }}
                .v5514-welcome-desktop-break {{ display: none; }}
            }}
        

    /* V5.5.17 mobile-only result hierarchy and compact panel spacing. */
    @media (max-width: 640px) {{
        /* Provider results flow continuously below their provider headings. */
        .stApp div.st-key-v5511_plantnet_results > div[data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5511_gemini_results > div[data-testid="stVerticalBlockBorderWrapper"] {{
            border: 0 !important;
            border-color: transparent !important;
            border-radius: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }}

        /* Simple View flows directly under Gemini Identification.
           Detailed Information and Scientific Publications are standalone expanders. */
        .stApp div.st-key-v5511_gemini_results div[data-testid="stExpander"] {{
            border: 1px solid #B8CFAC !important;
            border-radius: 14px !important;
            background: #FFFFFF !important;
            box-shadow: none !important;
            margin: 0.35rem 0 !important;
        }}
        .stApp div.st-key-v5511_gemini_results div[data-testid="stExpander"] details {{
            border: 0 !important;
            background: transparent !important;
        }}

        /* PlantNet: no shared results frame; retain the top-ranked callout
           and each individual candidate card as separate bordered cards. */
        .stApp div.st-key-v5511_plantnet_results div[data-testid="stVerticalBlockBorderWrapper"]:has(.st-key-v5511_plantnet_candidate_grid) {{
            border: 0 !important;
            border-color: transparent !important;
            border-radius: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] {{
            border: 1px solid #B8CFAC !important;
            border-radius: 13px !important;
            background: #FFFFFF !important;
            box-shadow: none !important;
            padding: 0.55rem !important;
            margin: 0.25rem 0 !important;
        }}
        /* Center each PlantNet reference image within its own candidate card. */
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] {{
            display: flex !important;
            flex-direction: column !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            text-align: center !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] > img,
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] img {{
            display: block !important;
            margin-left: auto !important;
            margin-right: auto !important;
            align-self: center !important;
            max-width: 100% !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] + div {{
            text-align: center !important;
        }}


        /* Tighten actual mobile row and vertical-block gaps between Photo,
           Gemini and PlantNet cards. */
        /* Compact the three stacked mobile panels at both column and block levels. */
        .stApp div.st-key-v5512_three_panel_layout [data-testid="stHorizontalBlock"] {{
            gap: 0 !important;
            row-gap: 0 !important;
            column-gap: 0 !important;
            margin: 0 !important;
            padding: 0 !important;
        }}
        .stApp div.st-key-v5512_three_panel_layout [data-testid="column"] {{
            padding: 0 !important;
            padding-top: 0 !important;
            padding-bottom: 0 !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5512_three_panel_layout [data-testid="column"] > div {{
            padding-top: 0 !important;
            padding-bottom: 0 !important;
            margin-top: 0 !important;
            margin-bottom: 0 !important;
        }}
        .stApp div.st-key-v5512_three_panel_layout [data-testid="stVerticalBlock"] {{
            gap: 0.25rem !important;
            row-gap: 0.25rem !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5512_photo_panel,
        .stApp div.st-key-v5512_gemini_panel,
        .stApp div.st-key-v5512_plantnet_panel {{
            margin: 0 !important;
            padding: 0 !important;
        }}
    }}


    /* V5.5.19 mobile corrections: override the earlier zero-gap/zero-padding
       rules that were cancelling the card spacing added in V5.5.18. */
    @media (max-width: 640px) {{
        .stApp div.st-key-v5512_three_panel_layout > div[data-testid="stHorizontalBlock"] {{
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
            gap: 0.75rem !important;
            row-gap: 0.75rem !important;
            margin: 0 !important;
            padding: 0 !important;
        }}
        .stApp div.st-key-v5512_three_panel_layout [data-testid="column"] {{
            box-sizing: border-box !important;
            width: 100% !important;
            max-width: 100% !important;
            flex: 0 0 100% !important;
            min-width: 0 !important;
            margin: 0 !important;
            padding: 0 !important;
        }}
        .stApp div.st-key-v5512_photo_panel,
        .stApp div.st-key-v5512_gemini_panel,
        .stApp div.st-key-v5512_plantnet_panel {{
            box-sizing: border-box !important;
            display: block !important;
            width: 100% !important;
            min-width: 0 !important;
            height: auto !important;
            min-height: 0 !important;
            margin: 0 !important;
            padding: 0.9rem !important;
            border: 1px solid #B8CFAC !important;
            border-radius: 16px !important;
            background: rgba(255,255,255,0.97) !important;
        }}
        .stApp div.st-key-v5512_photo_panel > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5512_gemini_panel > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5512_plantnet_panel > div[data-testid="stVerticalBlock"] {{
            box-sizing: border-box !important;
            width: 100% !important;
            min-width: 0 !important;
            padding: 0.1rem !important;
            gap: 0.55rem !important;
            row-gap: 0.55rem !important;
        }}
        .stApp div.st-key-v5512_photo_panel h3,
        .stApp div.st-key-v5512_gemini_panel h3,
        .stApp div.st-key-v5512_plantnet_panel h3 {{
            margin: 0 0 0.35rem 0 !important;
            line-height: 1.35 !important;
            text-align: left !important;
        }}
        .stApp div.st-key-v5512_photo_panel p,
        .stApp div.st-key-v5512_gemini_panel p,
        .stApp div.st-key-v5512_plantnet_panel p,
        .stApp div.st-key-v5512_photo_panel [data-testid="stCaptionContainer"],
        .stApp div.st-key-v5512_gemini_panel [data-testid="stCaptionContainer"],
        .stApp div.st-key-v5512_plantnet_panel [data-testid="stCaptionContainer"] {{
            margin-top: 0.15rem !important;
            margin-bottom: 0.45rem !important;
            line-height: 1.48 !important;
            text-align: left !important;
            overflow-wrap: anywhere !important;
            word-break: normal !important;
        }}
        .stApp div.st-key-v5512_gemini_panel div.stButton,
        .stApp div.st-key-v5512_plantnet_panel div.stButton {{
            margin-top: 0.35rem !important;
            padding-top: 0 !important;
        }}

        /* The shared provider result border must not enclose the Simple View
           and Explore More headings on mobile. Match both possible Streamlit
           keyed-container DOM shapes; keep the Quick Identification card. */
        .stApp div.st-key-v5511_gemini_results[data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5511_gemini_results > div[data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5511_plantnet_results[data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5511_plantnet_results > div[data-testid="stVerticalBlockBorderWrapper"] {{
            border: 0 !important;
            border-color: transparent !important;
            border-radius: 0 !important;
            background: transparent !important;
            box-shadow: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5511_gemini_results > div[data-testid="stVerticalBlock"],
        .stApp div.st-key-v5511_plantnet_results > div[data-testid="stVerticalBlock"] {{
            gap: 0.65rem !important;
            row-gap: 0.65rem !important;
            padding: 0 !important;
        }}

        /* Simple View is a plain heading. Quick Identification is its own
           always-visible bordered parent section (not an expander). */
        /* PlantNet candidates stack at full card width on phones. This fixes
           the narrow three-column layout that constrained 150px images. */
        .stApp div.st-key-v5511_plantnet_candidate_grid > div[data-testid="stHorizontalBlock"] {{
            display: flex !important;
            flex-direction: column !important;
            align-items: stretch !important;
            gap: 0.75rem !important;
            row-gap: 0.75rem !important;
            width: 100% !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="column"] {{
            box-sizing: border-box !important;
            display: flex !important;
            flex: 0 0 100% !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
            padding: 0 !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="column"] > div {{
            box-sizing: border-box !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 0 !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stVerticalBlockBorderWrapper"] {{
            box-sizing: border-box !important;
            width: 100% !important;
            border: 1px solid #B8CFAC !important;
            border-radius: 14px !important;
            background: #FFFFFF !important;
            box-shadow: none !important;
            padding: 0.8rem !important;
            margin: 0 !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] {{
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            max-width: 100% !important;
            margin: 0 auto !important;
            text-align: center !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] > div {{
            width: 100% !important;
            max-width: 100% !important;
            margin: 0 auto !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid [data-testid="stImage"] img {{
            display: block !important;
            width: 100% !important;
            max-width: 100% !important;
            height: auto !important;
            max-height: 220px !important;
            object-fit: contain !important;
            object-position: center center !important;
            margin: 0 auto !important;
        }}
        .stApp div.st-key-v5511_plantnet_candidate_grid figcaption {{
            width: 100% !important;
            text-align: center !important;
            overflow-wrap: anywhere !important;
        }}

        /* Make publication notices visibly different from publication records. */
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlert"] > [data-testid="stAlertContainer"],
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] {{
            box-sizing: border-box !important;
            display: block !important;
            border: 2px solid #D6A84F !important;
            border-left: 6px solid #A66B18 !important;
            border-radius: 12px !important;
            background: #FFF4D8 !important;
            padding: 0.75rem 0.85rem !important;
            margin: 0.65rem 0 !important;
            box-shadow: 0 1px 4px rgba(120,82,20,0.12) !important;
        }}
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] *,
        .stApp div.st-key-v5518_publications_expander [data-testid="stAlertContainer"] p {{
            color: #593B12 !important;
            opacity: 1 !important;
        }}
        .stApp div[class*="st-key-v5516_publication_abstract_"] [data-testid="stMarkdownContainer"] p {{
            display: -webkit-box !important;
            -webkit-box-orient: vertical !important;
            -webkit-line-clamp: 3 !important;
            line-clamp: 3 !important;
            overflow: hidden !important;
        }}
    }}



        /* The Simple View content has one parent card; no nested Quick ID box. */
        .stApp div.st-key-v5519_simple_view_content[data-testid="stVerticalBlockBorderWrapper"],
        .stApp div.st-key-v5519_simple_view_content > div[data-testid="stVerticalBlockBorderWrapper"] {{
            box-sizing: border-box !important;
            width: 100% !important;
            padding: 0.85rem !important;
            border: 1px solid #B8CFAC !important;
            border-radius: 14px !important;
            background: #FFFFFF !important;
            margin: 0.35rem 0 0.75rem !important;
        }}
    }}


</style>
        <div role="note" style="
            box-sizing: border-box;
            width: 100%;
            margin: 0.9rem 0 1.1rem 0;
            padding: 1.05rem 1.1rem;
            background-color: #E5F0DE;
            border: 1px solid #72A85A;
            border-left: 5px solid #347A45;
            border-radius: 15px;
            color: #1F3025;
            font-size: {welcome_font_size};
            font-weight: 650;
            line-height: 1.55;
            opacity: 1;
            overflow-wrap: normal;
            word-break: normal;
        ">
            {welcome_content}
        </div>
        """),
        unsafe_allow_html=True
    )

def _v5515_queue_identification_retry(provider):
    """Queue a provider retry before Streamlit performs its normal rerun."""
    st.session_state["identification_retry_provider"] = provider
    st.session_state["identification_error"] = None


plantnet_button = False
identify_button = False

_saved_image_bytes_before_upload = st.session_state.get("identification_image_bytes", b"")
if uploaded_file or _saved_image_bytes_before_upload:
    raw_image_bytes = uploaded_file.getvalue() if uploaded_file else _saved_image_bytes_before_upload
    active_image_name = uploaded_file.name if uploaded_file else st.session_state.get("identification_image_name", "plant_photo.jpg")
    try:
        if uploaded_file:
            current_image_bytes = _v55_validate_and_prepare_upload(raw_image_bytes)
            active_image_name = os.path.splitext(os.path.basename(active_image_name or "plant_photo"))[0] + ".jpg"
            active_image_type = "image/jpeg"
        else:
            # Session bytes were already validated and normalized on initial upload.
            current_image_bytes = raw_image_bytes
            active_image_type = st.session_state.get("identification_image_type", "image/jpeg")
        image = Image.open(BytesIO(current_image_bytes)).convert("RGB")
    except Exception as upload_error:
        if language == "தமிழ்":
            tamil_upload_errors = {
                "The uploaded file is empty or invalid.": "பதிவேற்றிய கோப்பு காலியாக உள்ளது அல்லது செல்லுபடியாகாது.",
                "The photo is too large. Please upload an image under 15 MB.": "புகைப்படம் 15 MB-ஐ விட பெரியது. 15 MB-க்கு குறைவான படத்தைத் தேர்ந்தெடுக்கவும்.",
                "Please upload a valid JPG or PNG image.": "செல்லுபடியாகும் JPG அல்லது PNG படத்தைப் பதிவேற்றவும்.",
                "The image dimensions are too large. Please choose a smaller photo.": "படத்தின் அளவுகள் மிகப் பெரியவை. சிறிய புகைப்படத்தைத் தேர்ந்தெடுக்கவும்.",
                "The image file is damaged or cannot be opened. Please choose another JPG or PNG photo.": "படக் கோப்பு சேதமடைந்துள்ளது அல்லது திறக்க முடியவில்லை. வேறு JPG அல்லது PNG புகைப்படத்தைத் தேர்ந்தெடுக்கவும்.",
            }
            safe_upload_message = tamil_upload_errors.get(
                str(upload_error),
                "புகைப்படத்தைச் செயலாக்க முடியவில்லை. வேறு JPG அல்லது PNG புகைப்படத்தைத் தேர்ந்தெடுக்கவும்."
            )
        else:
            safe_upload_message = (
                str(upload_error) if isinstance(upload_error, ValueError)
                else "The image could not be processed. Please choose another JPG or PNG photo."
            )
        st.error(safe_upload_message)
        st.stop()
    if (
        st.session_state.get("identification_result") is None
        and not st.session_state.get("identification_error")
        and not st.session_state.get("identification_retry_provider")
    ):
        with st.container(key="v5524_upload_layout"):
            photo_column, provider_column = st.columns([1, 1.08], gap="small")
            with photo_column:
                st.image(
                    image,
                    caption="உங்கள் புகைப்படம்" if language == "தமிழ்" else "Your photograph",
                    width="stretch",
                    alt="பதிவேற்றிய தாவரப் புகைப்படம்" if language == "தமிழ்" else "Uploaded plant photograph"
                )
            with provider_column:
                if _APP_PROVIDER_MODE == "plantnet":
                    plantnet_button = st.button(
                        "📷 PlantNet Identify",
                        type="primary", width="stretch", key="v5511_plantnet_identify"
                    )
                elif _APP_PROVIDER_MODE == "gemini":
                    identify_button = st.button(
                        "🌱 Gemini Identify",
                        type="primary", width="stretch", key="v5511_gemini_identify"
                    )
                else:
                    identify_button = st.button(
                        "🌱 Gemini Identify",
                        type="primary", width="stretch", key="v5511_gemini_identify"
                    )
                    plantnet_button = st.button(
                        "📷 PlantNet Identify",
                        type="secondary", width="stretch", key="v5511_plantnet_identify"
                    )
    if (
        st.session_state.get("identification_result") is None
        and not st.session_state.get("identification_error")
        and not st.session_state.get("identification_retry_provider")
    ):
        render_botanical_welcome_card()
    else:
        st.markdown('<div id="v55-result-start" aria-hidden="true"></div>', unsafe_allow_html=True)
        with st.container(key="v5523_result_photo_compact"):
            st.image(
                image,
                caption="அடையாளத்திற்குப் பயன்படுத்திய புகைப்படம்" if language == "தமிழ்" else "Photo used for this result",
                width=360,
                alt="அடையாளம் காண பயன்படுத்திய தாவரப் புகைப்படம்" if language == "தமிழ்" else "Plant photograph used for identification"
            )

    saved_image_bytes = st.session_state.get("identification_image_bytes")

    if saved_image_bytes != current_image_bytes:
        st.session_state.pop("identification_result", None)
        st.session_state.pop("identification_original_common_name", None)
        st.session_state.pop("identification_image_bytes", None)
        st.session_state.pop("identification_provider", None)
        st.session_state.pop("identification_error", None)
        st.session_state.pop("identification_error_provider", None)

    # Keep the validated photo available for a provider-specific retry/error view.
    st.session_state["identification_image_bytes"] = current_image_bytes
    st.session_state["identification_image_name"] = active_image_name
    st.session_state["identification_image_type"] = active_image_type or "image/jpeg"

    _retry_provider = st.session_state.pop("identification_retry_provider", None)
    identify_button = identify_button or _retry_provider == "Gemini"
    plantnet_button = plantnet_button or _retry_provider == "PlantNet"

    if identify_button or plantnet_button or st.session_state.get("identification_result") is not None:

        st.session_state["identification_error"] = None

        try:

            if identify_button or plantnet_button:

                if plantnet_button:
                    with st.spinner(
                        "Pl@ntNet புகைப்படப் பரிந்துரைகளைப் பெறுகிறது..."
                        if language == "தமிழ்"
                        else "Getting photo-based suggestions from Pl@ntNet..."
                    ):
                        result = identify_with_plantnet(
                            current_image_bytes,
                            active_image_name,
                            active_image_type or "image/jpeg",
                            output_language=language
                        )
                    provider = "PlantNet"

                else:
                    with st.spinner(
                        "Gemini AI தாவரத்தை ஆராய்கிறது..."
                        if language == "தமிழ்"
                        else "Gemini AI is exploring your plant..."
                    ):
                        result = identify_plant(
                            image,
                            "Tamil" if language == "தமிழ்" else "English"
                        )
                    provider = "Gemini"

                st.session_state["identification_result"] = result
                # Preserve the provider's original common name separately. Display-language
                # mapping must never overwrite the saved identification result.
                st.session_state["identification_original_common_name"] = str(
                    result.get("common_name", "") or ""
                ) if provider == "Gemini" and isinstance(result, dict) else ""
                st.session_state["identification_provider"] = provider
                st.session_state["identification_language"] = language
                st.session_state["identification_image_bytes"] = current_image_bytes
                st.session_state["identification_image_name"] = active_image_name
                st.session_state["identification_image_type"] = active_image_type or "image/jpeg"
                # Re-render immediately into the selected provider's dedicated result view.
                st.rerun()

            else:
                result = st.session_state["identification_result"]
                provider = st.session_state.get(
                    "identification_provider", "Gemini"
                )

            identified_language = st.session_state.get(
                "identification_language", "English"
            )
            if provider == "Gemini" and identified_language != language:
                st.info(
                    "இந்த முடிவு ஆங்கிலத்தில் உருவாக்கப்பட்டது. தமிழில் தகவல்களைப் பெற, தமிழைத் தேர்ந்தெடுத்து மீண்டும் தாவரத்தை அடையாளம் காண்க."
                    if language == "தமிழ்"
                    else "This result was generated in Tamil. Select English and identify the plant again to receive English descriptions."
                )

            with st.container(
                border=True,
                key=("v5511_plantnet_results" if provider == "PlantNet" else "v5511_gemini_results")
            ):
                if provider == "PlantNet":
                    if language == "தமிழ்":
                        st.caption("தமிழ் பெயர்கள் தோராயமான மொழிபெயர்ப்புகள்; துல்லியத்திற்காக அசல் அறிவியல் பெயரும் காட்டப்படுகிறது.")

                    _V53_PROFILE_DATA = _v53_load_profiles()

                    st.divider()
                    st.subheader(
                        "🌿 Pl@ntNet புகைப்பட அடையாளம்"
                        if language == "தமிழ்"
                        else "🌿 PlantNet Photo Identification"
                    )

                    st.caption(
                        "அடையாளப் பரிந்துரைகள் Pl@ntNet மூலம் வழங்கப்பட்டன."
                        if language == "தமிழ்"
                        else "Identification suggestions provided by Pl@ntNet."
                    )

                    with st.container(border=True):
                        st.markdown(
                            (
                                "**⭐ முதன்மைப் பரிந்துரை — மற்ற பரிந்துரைகளுடன் ஒப்பிடுங்கள்**  \n"
                                "முதல் பரிந்துரை அதிகப் பொருத்த மதிப்பெண் பெற்றது; இது நிகழ்தகவோ உறுதியான அடையாளமோ அல்ல."
                                if language == "தமிழ்"
                                else
                                "**⭐ Top-ranked suggestion — compare it with the other suggestions**  \n"
                                "The first suggestion has the highest match score; the score is not a probability or confirmed identification."
                            )
                        )
                    with st.container(border=False):
                        candidates = result.get("candidates", [])
        
                        if not isinstance(candidates, list):
                            candidates = []
        
                        if not candidates and isinstance(result.get("best_match"), dict):
                            candidates = [result["best_match"]]
        
                        if not candidates:
                            st.warning(
                                "சரிபார்க்கக்கூடிய தாவரப் பரிந்துரைகள் கிடைக்கவில்லை."
                                if language == "தமிழ்"
                                else "No valid plant suggestions were returned."
                            )
        
                        with st.container(key="v5511_plantnet_candidate_grid"):
                            candidate_columns = st.columns(min(3, max(1, len(candidates))), gap="small")

                            for index, candidate in enumerate(candidates[:3], start=1):
            
                                if not isinstance(candidate, dict):
                                    continue
            
                                scientific = str(
                                    candidate.get("scientific_name") or ""
                                ).strip()
            
                                if not scientific:
                                    continue
            

                                with candidate_columns[index - 1]:
                                    with st.container(border=True):
                                        _pn_medals = {1: "🥇", 2: "🥈", 3: "🥉"}
                                        _pn_rank = _pn_medals.get(index, "🌿")
                                        st.markdown(
                                            f"### {_pn_rank} " + (
                                                f"பரிந்துரை {index}" if language == "தமிழ்"
                                                else f"Suggestion {index}"
                                            )
                                        )
                                        if language == "தமிழ்":
                                            with st.spinner("தமிழ் அறிவியல் பெயர் வடிவம் தயாராகிறது..."):
                                                _scientific_tamil = _v55_paar_tamil_display(scientific)
                                            if _scientific_tamil and _scientific_tamil != scientific:
                                                st.markdown(
                                                    "**அறிவியல் பெயர் (தமிழ் ஒலிபெயர்ப்பு):** *"
                                                    + _scientific_tamil + "*"
                                                )
                                                st.caption("அசல் அறிவியல் பெயர்: *" + scientific + "*")
                                            else:
                                                st.markdown("**அறிவியல் பெயர் (அசல்):** *" + scientific + "*")
                                                st.caption("தமிழ் ஒலிபெயர்ப்பு கிடைக்கவில்லை; அசல் அறிவியல் பெயர் பாதுகாக்கப்பட்டுள்ளது.")
                                        else:
                                            st.markdown("**Scientific name:** *" + scientific + "*")

                                        common_names = candidate.get("common_names", [])
                    
                                        if not isinstance(common_names, list):
                                            common_names = []
                    
                                        common_names = [
                                            str(name).strip()
                                            for name in common_names
                                            if isinstance(name, str) and name.strip()
                                        ]
                    
                                        # In Tamil mode, prefer a verified Tamil vernacular name
                                        # from the curated resolver / GBIF. Never translate a
                                        # botanical common name literally or invent a local name.
                                        if language == "தமிழ்":
                                            tamil_name = resolve_tamil_common_name(
                                                common_names[0] if common_names else "",
                                                candidate.get("profile_match_name") or scientific
                                            )
                                            if tamil_name and not tamil_name.startswith("தமிழ்ப் பெயர் பதிவில்"):
                                                st.write("பொதுப் பெயர்: " + tamil_name)
                                                if common_names:
                                                    st.caption("Pl@ntNet வழங்கிய அசல் பொதுப் பெயர்கள்: " + ", ".join(common_names[:3]))
                                            elif common_names:
                                                translated_common = [
                                                    _v55_paar_tamil_display(name) for name in common_names[:3]
                                                ]
                                                translated_pairs = list(zip(translated_common, common_names[:3]))
                                                successful_common_translations = [
                                                    translated for translated, original in translated_pairs
                                                    if translated != original
                                                ]
                                                untranslated_common_names = [
                                                    original for translated, original in translated_pairs
                                                    if translated == original
                                                ]
                                                if successful_common_translations:
                                                    st.write(
                                                        "பொதுப் பெயர் (Paar தமிழ் மொழிபெயர்ப்பு): "
                                                        + ", ".join(successful_common_translations)
                                                    )
                                                    st.caption("இவை தானியங்கி மொழிபெயர்ப்புகள்; உறுதிப்படுத்தப்பட்ட உள்ளூர் பெயர்கள் அல்ல.")
                                                    if untranslated_common_names:
                                                        st.caption("தமிழில் மொழிபெயர்க்கப்படாத அசல் பெயர்கள்: " + ", ".join(untranslated_common_names))
                                                else:
                                                    st.write("ஆங்கிலப் பொதுப் பெயர்: " + ", ".join(common_names[:3]))
                                                    st.caption("தமிழ் மொழிபெயர்ப்பு கிடைக்கவில்லை; அசல் பெயர் காட்டப்படுகிறது.")
                                                st.caption("PlantNet அசல் பெயர்: " + ", ".join(common_names[:3]))
                                            else:
                                                st.write("தமிழ்ப் பெயர் பதிவில் கிடைக்கவில்லை.")
                                        elif common_names:
                                            st.write("Common names: " + ", ".join(common_names[:5]))
                                        else:
                                            st.write(
                                                "பொதுப் பெயர் வழங்கப்படவில்லை."
                                                if language == "தமிழ்"
                                                else "Common name not provided by PlantNet."
                                            )
                
                                        confidence = candidate.get("confidence")
                                        if isinstance(confidence, (int, float)):
                                            st.metric(
                                                "பொருத்த மதிப்பெண்" if language == "தமிழ்" else "Match score",
                                                f"{confidence * 100:.1f}%"
                                            )
                
                                        with st.expander(
                                            "மேலும் அறிய" if language == "தமிழ்" else "Explore More"
                                        ):
                                            family = candidate.get("family")
                                            if isinstance(family, str) and family.strip():
                                                family_display = (
                                                    _v55_paar_tamil_display(family.strip())
                                                    if language == "தமிழ்" else family.strip()
                                                )
                                                st.caption(
                                                    ("தாவரக் குடும்பம்: " if language == "தமிழ்" else "Family: ")
                                                    + family_display
                                                )
                                                if language == "தமிழ்":
                                                    st.caption(
                                                        ("அசல் குடும்பப் பெயர்: " if family_display != family.strip() else "குடும்பத்தின் அசல் பெயர்: ")
                                                        + family.strip()
                                                    )
                                                    if family_display == family.strip():
                                                        st.caption("தமிழ் மொழிபெயர்ப்பு கிடைக்கவில்லை; அசல் பெயர் பாதுகாக்கப்பட்டுள்ளது.")

                                            # Show the closest PlantNet reference photo with attribution.
                                            reference_images = candidate.get("reference_images", [])
                                            if isinstance(reference_images, list) and reference_images:
                                                for ref_image in reference_images[:1]:
                                                    if not isinstance(ref_image, dict):
                                                        continue
                                                    image_url = ref_image.get("url", "")
                                                    if isinstance(image_url, dict):
                                                        image_url = (
                                                            image_url.get("m") or image_url.get("s")
                                                            or image_url.get("l") or image_url.get("o") or ""
                                                        )
                                                    if not image_url:
                                                        alternate_urls = ref_image.get("urls", [])
                                                        if isinstance(alternate_urls, list) and alternate_urls:
                                                            image_url = alternate_urls[0]
                                                    if not isinstance(image_url, str):
                                                        continue
                                                    parsed_image_url = urlparse(image_url)
                                                    image_host = (parsed_image_url.hostname or "").lower()
                                                    try:
                                                        safe_image_endpoint = (
                                                            parsed_image_url.scheme == "https"
                                                            and not parsed_image_url.username
                                                            and not parsed_image_url.password
                                                            and parsed_image_url.port in (None, 443)
                                                            and (image_host == "plantnet.org" or image_host.endswith(".plantnet.org"))
                                                        )
                                                    except ValueError:
                                                        safe_image_endpoint = False
                                                    if not safe_image_endpoint:
                                                        continue
                                                    author = str(ref_image.get("author") or "").strip()
                                                    license_name = str(ref_image.get("license") or "").strip()
                                                    # Do not display third-party reference imagery unless both
                                                    # contributor and licence metadata are available.
                                                    if not author or not license_name:
                                                        continue
                                                    try:
                                                        st.image(
                                                            image_url,
                                                            width=150,
                                                            alt="Pl@ntNet வழங்கிய ஒப்பீட்டுத் தாவரப் படம்" if language == "தமிழ்" else "Plant reference image supplied by PlantNet",
                                                            caption=(
                                                                "Pl@ntNet reference photo — compare visible plant features"
                                                                if language != "தமிழ்"
                                                                else "Pl@ntNet ஒத்த ஒப்பீட்டுப் படம் — இலை, பூ, பழம் போன்ற தோற்றங்களை ஒப்பிடுங்கள்; இது அதே செடியின் படம் என்று உறுதி இல்லை"
                                                            )
                                                        )
                                                        citation = ref_image.get("citation", "")
                                                        if isinstance(citation, str) and citation.strip():
                                                            credit_line = citation.strip()
                                                        else:
                                                            credit_line = f"Photo: {author} / Pl@ntNet · {license_name}"
                                                        st.caption(
                                                            "படத்தின் மூலக் குறிப்பு: " + credit_line
                                                            if language == "தமிழ்" else credit_line
                                                        )
                                                    except Exception:
                                                        # A missing/unavailable reference image must not
                                                        # affect the identification result itself.
                                                        st.caption(
                                                            "Reference image unavailable."
                                                            if language != "தமிழ்"
                                                            else "ஒப்பீட்டுப் படம் தற்போது கிடைக்கவில்லை."
                                                        )
                        
                                            # V5.3: display the prepared bilingual profile for known plants.
                                            profile = _v53_match_profile(
                                                candidate.get("profile_match_name") or scientific,
                                                _V53_PROFILE_DATA
                                            )
                        
                                            if profile:
                                                if index == 1:
                                                    st.caption(
                                                        "கல்வி நோக்கத்திற்கான தொகுக்கப்பட்ட தாவரக் குறிப்பு; நிபுணர் மதிப்பாய்வு இன்னும் நிறைவுபெறவில்லை."
                                                        if language == "தமிழ்"
                                                        else "Curated educational plant profile; expert review is not yet complete."
                                                    )
                                                lang_key = "ta" if language == "தமிழ்" else "en"
                                                profile_fields = [
                                                    ("common_name", "தாவரத்தின் பொதுப் பெயர்:", "Profile common name:"),
                                                    ("plant_type", "தாவர வகை:", "Plant type:"),
                                                    ("description", "விளக்கம்:", "Description:"),
                                                    ("characteristics", "அடையாளப் பண்புகள்:", "Identifying characteristics:"),
                                                    ("habitat", "வாழிடம்:", "Habitat:"),
                                                ]
                        
                                                for field, tamil_label, english_label in profile_fields:
                                                    value = profile.get(field, {}).get(lang_key, "")
                                                    if value:
                                                        label = tamil_label if lang_key == "ta" else english_label
                                                        st.markdown(f"**{label}** {value}")
                        
                        
                                            # V5.3: GBIF description + Paar translation.
                                            # Only the top unknown PlantNet candidate is queried.
                                            # Known plants continue using the curated bilingual profiles.
                                            if not profile and index == 1:
                                                _gbif_load_key = (
                                                    "v55_gbif_details_loaded_"
                                                    + re.sub(r"[^A-Za-z0-9_]+", "_", scientific)[:60]
                                                )
                                                if st.button(
                                                    "GBIF தாவர விளக்கத்தைப் பெறுக" if language == "தமிழ்"
                                                    else "Load GBIF botanical description",
                                                    key=_gbif_load_key + "_button"
                                                ):
                                                    st.session_state[_gbif_load_key] = True

                                                if st.session_state.get(_gbif_load_key):
                                                    try:
                                                        with st.spinner(
                                                            "தாவர விளக்கத்தைப் பெறுகிறது..."
                                                            if language == "தமிழ்"
                                                            else "Retrieving botanical description..."
                                                        ):
                                                            verification = verify_plant_name(
                                                                candidate.get("profile_match_name")
                                                                or scientific
                                                            )
                            
                                                            description_data = None
                            
                                                            if (
                                                                verification.get("verified")
                                                                and verification.get("taxon_key")
                                                            ):
                                                                description_data = _v55_cached_gbif_description(
                                                                    verification["taxon_key"]
                                                                )
                            
                                                        if (
                                                            isinstance(description_data, dict)
                                                            and description_data.get("status")
                                                            == "description_found"
                                                        ):
                                                            description_en = description_data.get(
                                                                "description_en", ""
                                                            )
                            
                                                            if description_en:
                            
                                                                if language == "தமிழ்":
                                                                    with st.spinner("தமிழ் மொழிபெயர்ப்பு தயாராகிறது..."):
                                                                        description_tamil = _v55_paar_tamil_display(description_en)

                                                                    if description_tamil != description_en:
                                                                        st.markdown("**தாவர விளக்கம்:** " + description_tamil)
                                                                        st.caption("Paar மூலம் மொழிபெயர்க்கப்பட்டது. இது தானியங்கி மொழிபெயர்ப்பு.")
                                                                    else:
                                                                        st.markdown("**ஆங்கில மூல விளக்கம்:** " + description_en)
                                                                        st.caption("தமிழ் மொழிபெயர்ப்பு கிடைக்கவில்லை; ஆங்கில விளக்கம் காட்டப்படுகிறது.")
                                                                else:
                                                                    st.markdown("**Botanical description:** " + description_en)

                                                                source_name = description_data.get(
                                                                    "source", ""
                                                                )
                                                                if source_name:
                                                                    st.caption(
                                                                        "Description source: " + source_name
                                                                        if language != "தமிழ்"
                                                                        else "விளக்கத்தின் மூலம்: " + source_name
                                                                    )
                            
                                                                gbif_url = description_data.get(
                                                                    "gbif_url", ""
                                                                )
                                                                if gbif_url:
                                                                    st.caption(
                                                                        "GBIF வகைப்பாட்டுப் பதிவு: " + gbif_url
                                                                        if language == "தமிழ்" else "GBIF record: " + gbif_url
                                                                    )
                            
                                                        else:
                                                            st.caption(
                                                                "GBIF-இல் பொருத்தமான தாவர விளக்கம் கிடைக்கவில்லை."
                                                                if language == "தமிழ்"
                                                                else "No suitable botanical description was available from GBIF."
                                                            )
                            
                                                    except Exception:
                                                        st.caption(
                                                            "GBIF விளக்கத்தைப் பெற முடியவில்லை; Pl@ntNet பரிந்துரைகள் பாதிக்கப்படவில்லை."
                                                            if language == "தமிழ்"
                                                            else "The GBIF description could not be loaded; PlantNet suggestions are unaffected."
                                                        )
                            

                                                else:
                                                    st.caption(
                                                        "மேலும் தாவர விளக்கத்தைப் பெற GBIF தேடலைத் தொடங்குங்கள்."
                                                        if language == "தமிழ்"
                                                        else "Select the button above to load the additional GBIF description."
                                                    )

                                        # Internal PlantNet score is retained for candidate data,
                                        # but is intentionally not displayed as public confidence.
                    
                                        st.divider()

                    st.warning(
                        "புகைப்படத்தின் அடிப்படையில் மட்டும் எந்தத் தாவரத்தையும் உண்ணவோ மருந்தாகப் பயன்படுத்தவோ வேண்டாம். அடையாளம் தவறாக இருக்கலாம்."
                        if language == "தமிழ்"
                        else
                        "Photo identification may be incorrect. Never consume or use a plant based only on an AI identification."
                    )

                else:
                    st.divider()

                    st.subheader(
                        "🌿 Gemini AI மூலம் தாவர அடையாளம்"
                        if language == "தமிழ்"
                        else "🌿 Gemini AI Identification"
                    )

                    st.caption(
                        "தாவர அடையாளம் Gemini AI மூலம் வழங்கப்பட்டது."
                        if language == "தமிழ்"
                        else "Plant identification provided by Gemini AI."
                    )

                    st.subheader("🌿 தாவர அடையாளம்" if language == "தமிழ்" else "🌿 Plant Identification")

                    scientific_name = result.get(
                        "scientific_name", ""
                    )

                    # Always start from the original Gemini name. The Tamil display
                    # value is a local presentation value, never written back into result.
                    original_common_name = st.session_state.get(
                        "identification_original_common_name"
                    ) or result.get("common_name") or ""
                    display_common_name = original_common_name or (
                        "அறியப்படாத தாவரம்"
                        if language == "தமிழ்"
                        else "Unknown plant"
                    )
                    identified_language_for_name = st.session_state.get(
                        "identification_language", "English"
                    )
                    if language == "தமிழ்" and identified_language_for_name == "தமிழ்":
                        display_common_name = resolve_tamil_common_name(
                            original_common_name,
                            scientific_name,
                        )
                    elif language == "தமிழ்":
                        display_common_name = original_common_name or "அறியப்படாத தாவரம்"

                    st.header(display_common_name)

                    render_gemini_identification_status(result, language)

                    scientific_name = re.sub(
                        r"\*",
                        "",
                        scientific_name
                    ).strip()

                    st.write(
                        f"**{'AI பரிந்துரைத்த அறிவியல் பெயர்' if language == 'தமிழ்' else 'AI suggested name'}:** "
                        f"*{scientific_name or ('கிடைக்கவில்லை' if language == 'தமிழ்' else 'Unknown')}*"
                    )

                    st.write(
                        "**தாவர வகை:**"
                        if language == "தமிழ்"
                        else "**Plant type:**",
                        result.get(
                            "plant_type",
                            "தெரியவில்லை" if language == "தமிழ்" else "Unknown"
                        )
                    )


            if provider == "Gemini":
                # SIMPLE VIEW — standalone heading, one always-visible parent card.
                st.subheader(
                    "🌱 எளிய பார்வை" if language == "தமிழ்" else "🌱 Simple View"
                )

                with st.container(border=True, key="v5519_simple_view_content"):
                    st.subheader(
                        "🔎 விரைவான தாவர அடையாளம்"
                        if language == "தமிழ்"
                        else "🔎 Quick Identification"
                    )
                    identification_text = result.get("identification")

                    if isinstance(identification_text, str) and identification_text.strip():
                        st.write(
                            translate_fixed_display_value(
                                "Quick Identification",
                                identification_text
                            )
                        )
                    else:
                        st.info(
                            "தாவர அடையாளத் தகவல்கள் கிடைக்கவில்லை."
                            if language == "தமிழ்"
                            else "Identification information unavailable."
                        )

                    # Public, always-visible plant summary.
                    render_v55_card(
                        "Botanical Characteristics",
                        result.get("characteristics"),
                        "🌼"
                    )

                    render_v55_card(
                        "Habitat and Distribution",
                        result.get("habitat"),
                        "🌍"
                    )

                    facts = result.get("quick_facts", [])
                    if isinstance(facts, list):
                        facts = [
                            fact for fact in facts
                            if isinstance(fact, str) and fact.strip()
                        ][:3]
                    else:
                        facts = []

                    if facts:
                        render_v55_card(
                            "Interesting Facts",
                            facts,
                            "🌱"
                        )

                    render_v55_card(
                        "Ecological Importance",
                        result.get("ecological_importance"),
                        "🐝"
                    )

                    render_v55_card(
                        "Documented Uses",
                        result.get("documented_uses"),
                        "📖"
                    )

                    st.warning(
                        "⚠️ AI மூலம் தாவரத்தை அடையாளம் காண்பது தவறாக இருக்கலாம். "
                        "இந்த முடிவை மட்டும் வைத்து எந்தத் தாவரத்தையும் உண்ணவோ பயன்படுத்தவோ வேண்டாம்."
                        if language == "தமிழ்"
                        else
                        "⚠️ Plant identification by AI may be incorrect. "
                        "Never eat or use a plant based only on this result."
                    )

            if provider != "PlantNet":
                st.subheader("📚 மேலும் அறிய" if language == "தமிழ்" else "📚 Explore More")

                with st.expander("விரிவான தகவல்கள்" if language == "தமிழ்" else "Detailed information"):

                    # GBIF VERIFICATION

                    st.divider()

                    st.subheader(
                        "🔬 தாவர அறிவியல் பெயர் சரிபார்ப்பு"
                        if language == "தமிழ்"
                        else "🔬 Botanical Name Check"
                    )

                    st.caption(
                        "GBIF தாவரத்தின் அறிவியல் பெயர் மற்றும் வகைப்பாட்டைச் சரிபார்க்கிறது. "
                        "புகைப்படத்தில் உள்ள தாவரத்தின் அடையாளத்தை இது உறுதிப்படுத்தாது."
                        if language == "தமிழ்"
                        else
                        "GBIF checks scientific-name taxonomy. "
                        "It does not verify the identity of the photographed plant."
                    )

                    invalid_scientific_names = {
                        "unknown",
                        "uncertain",
                        "not applicable",
                        "not available",
                        "information unavailable",
                        "none",
                        "null"
                    }

                    if (
                        isinstance(scientific_name, str)
                        and scientific_name.strip()
                        and scientific_name.strip().lower()
                        not in invalid_scientific_names
                    ):

                        try:

                            with st.spinner(
                                "தாவர அறிவியல் பெயர் சரிபார்க்கப்படுகிறது..."
                                if language == "தமிழ்"
                                else "Verifying botanical name..."
                            ):

                                verification = verify_plant_name(
                                    scientific_name
                                )

                            if verification["verified"]:

                                st.success(
                                    "✅ GBIF வகைப்பாட்டுப் பொருத்தம் கண்டறியப்பட்டது"
                                    if language == "தமிழ்"
                                    else "✅ GBIF Taxonomy Match Found"
                                )

                                st.markdown(
                                    (
                                        "**ஏற்றுக்கொள்ளப்பட்ட அறிவியல் பெயர்:** "
                                        if language == "தமிழ்"
                                        else "**Accepted scientific name:** "
                                    )
                                    + f"*{verification['accepted_name']}*"
                                )

                                st.write(
                                    (
                                        "**தாவரக் குடும்பம்:**"
                                        if language == "தமிழ்"
                                        else "**Botanical family:**"
                                    ),
                                    verification["family"] or (
                                        "கிடைக்கவில்லை" if language == "தமிழ்" else "Unavailable"
                                    )
                                )

                                if verification["original_status"] == "SYNONYM":

                                    st.caption(
                                        (
                                            "AI பரிந்துரைத்த பெயர் ஒரு மாற்றுப் பெயராகும். "
                                            "மேலே ஏற்றுக்கொள்ளப்பட்ட பெயர் காட்டப்பட்டுள்ளது."
                                            if language == "தமிழ்"
                                            else
                                            "The AI suggested a synonym. "
                                            "The accepted name is displayed above."
                                        )
                                    )

                            else:

                                st.warning(
                                    (
                                        "GBIF-இல் நம்பகமான வகைப்பாட்டுப் பொருத்தம் கிடைக்கவில்லை. "
                                        "இது புகைப்பட அடையாளத்தை உறுதிப்படுத்தவோ மறுக்கவோ செய்யாது."
                                        if language == "தமிழ்"
                                        else
                                        "No reliable taxonomic match was found in GBIF. "
                                        "This does not confirm or reject the photo identification."
                                    )
                                )

                        except Exception:

                            st.warning(
                                (
                                    "தாவர அறிவியல் பெயர் சரிபார்ப்பு தற்காலிகமாகக் கிடைக்கவில்லை."
                                    if language == "தமிழ்"
                                    else "Botanical verification is temporarily unavailable."
                                )
                            )

                    else:

                        st.warning(
                            (
                                "அறிவியல் பெயர் சரிபார்ப்புக்குக் கிடைக்கவில்லை."
                                if language == "தமிழ்"
                                else "A scientific name was not available for verification."
                            )
                        )

                    render_v55_group(
                        "Uses and Safety",
                        [
                            ("Medicinal Importance", result.get("medicinal_importance"), "💊"),
                            ("Food Uses", result.get("food_uses"), "🍎"),
                            ("Edibility Classification", result.get("edibility"), "🌿"),
                            ("Toxicity Information", result.get("toxicity"), "☠️"),
                            ("Toxic Plant Parts", result.get("toxic_parts"), "⚠️"),
                            ("Safety Information", result.get("safety"), "🛡️"),
                        ],
                        "🛡️",
                        container_key="v5511_gemini_uses_safety_group"
                    )

                    render_v55_group(
                        "Scientific Evidence",
                        [
                            ("Evidence Quality", result.get("evidence_quality"), "🔬"),
                            ("Scientific References", result.get("scientific_references"), "📚"),
                            ("Identification Limitations", result.get("limitations"), "🔍"),
                        ],
                        "🔬",
                        container_key="v5511_gemini_scientific_evidence_group"
                    )

                    # Publication lookup/display is optional. Keep the
                    # Gemini analysis visible even if publication metadata is malformed.
                    st.divider()


                with st.expander("📚 அறிவியல் வெளியீடுகள்" if language == "தமிழ்" else "📚 Scientific Publications", key="v5518_publications_expander"):
                    # SCIENTIFIC PUBLICATION SEARCH

                    publication_data = {
                        "publications": [],
                        "sources_checked": [],
                        "errors": []
                    }

                    if (
                        isinstance(scientific_name, str)
                        and scientific_name.strip()
                        and scientific_name.strip().lower()
                        not in invalid_scientific_names
                    ):

                        try:

                            with st.spinner(
                                "அறிவியல் வெளியீடுகள் தேடப்படுகின்றன..."
                                if language == "தமிழ்"
                                else "Searching scientific publications..."
                            ):

                                publication_data = search_scientific_publications(
                                    scientific_name
                                )


                        except Exception:

                            st.warning(
                                (
                                    "அறிவியல் வெளியீடுகள் தேடல் தற்காலிகமாகக் கிடைக்கவில்லை."
                                    if language == "தமிழ்"
                                    else "Scientific publication search is temporarily unavailable."
                                )
                            )

                    else:

                        st.info(
                            (
                                "சரியான அறிவியல் பெயர் கிடைக்காததால் வெளியீடுகள் தேடல் தவிர்க்கப்பட்டது."
                                if language == "தமிழ்"
                                else
                                "Publication search skipped because a valid scientific "
                                "name was not available."
                            )
                        )


                    try:
                        show_publication_results(publication_data)
                    except Exception:
                        logging.exception("Scientific publication rendering failed")
                        st.info(
                            "அறிவியல் வெளியீட்டுப் பகுதியை இப்போது காட்ட முடியவில்லை. மற்ற Gemini முடிவுகள் பாதிக்கப்படவில்லை."
                            if language == "தமிழ்"
                            else "Scientific publications could not be displayed right now. The rest of the Gemini result is unaffected."
                        )

                # V5.5 shared downloads: use the saved result and photo; no new API calls.
            try:
                _v55_common = ""
                _v55_scientific = ""
                _v55_family = ""
                _v55_facts = []
                _v55_safety = ""

                _v55_export_language = language
                if isinstance(result, dict) and provider == "Gemini" and result.get("provider") != "PlantNet":
                    # Gemini descriptions and facts are generated in the saved identification
                    # language. Keep exports in that same language even if the UI is switched.
                    _v55_export_language = st.session_state.get(
                        "identification_language", "English"
                    )
                    _v55_common = str(
                        st.session_state.get("identification_original_common_name")
                        or result.get("common_name", "") or ""
                    )
                    if _v55_export_language == "தமிழ்":
                        _v55_common = resolve_tamil_common_name(
                            _v55_common, result.get("scientific_name", "")
                        )
                    _v55_scientific = str(result.get("scientific_name", "") or "")
                    _v55_family = str(result.get("plant_family", "") or "")
                    _v55_facts = result.get("quick_facts", [])
                    if not _v55_facts:
                        _v55_facts = result.get("characteristics", [])
                    _v55_safety = _v55_export_text(result.get("safety", ""))

                elif (
                    isinstance(result, dict)
                    and provider == "PlantNet"
                    and result.get("provider") == "PlantNet"
                ):
                    # PlantNet exports use only the saved PlantNet candidates.
                    # No Gemini fields or stale Gemini facts are read here.
                    _v55_candidates = result.get("candidates", [])
                    _v55_facts = []
                    _v55_safety = (
                        "Pl@ntNet புகைப்படப் பொருத்த மதிப்பெண்கள் உறுதியான அடையாளம் அல்ல. "
                        "புகைப்படத்தின் அடிப்படையில் மட்டும் எந்தத் தாவரத்தையும் உண்ணவோ மருந்தாகப் பயன்படுத்தவோ வேண்டாம்."
                        if language == "தமிழ்" else
                        "Pl@ntNet photo-match scores are not proof of identity. "
                        "Never consume or use a plant based only on photo identification."
                    )
                    if isinstance(_v55_candidates, list) and _v55_candidates:
                        for _pn_export_index, _pn_export_candidate in enumerate(_v55_candidates[:3], start=1):
                            if not isinstance(_pn_export_candidate, dict):
                                continue
                            _pn_export_scientific = str(
                                _pn_export_candidate.get("scientific_name") or ""
                            ).strip()
                            if not _pn_export_scientific:
                                continue
                            _pn_export_names = _pn_export_candidate.get("common_names", [])
                            if not isinstance(_pn_export_names, list):
                                _pn_export_names = []
                            _pn_export_names = [
                                str(n).strip() for n in _pn_export_names
                                if isinstance(n, str) and n.strip()
                            ]
                            _pn_export_common = _pn_export_names[0] if _pn_export_names else (
                                "பெயர் கிடைக்கவில்லை" if language == "தமிழ்" else "Name unavailable"
                            )
                            if language == "தமிழ்":
                                _pn_export_tamil = resolve_tamil_common_name(
                                    _pn_export_names[0] if _pn_export_names else "",
                                    _pn_export_candidate.get("profile_match_name") or _pn_export_scientific
                                )
                                if _pn_export_tamil and not _pn_export_tamil.startswith("தமிழ்ப் பெயர் பதிவில்"):
                                    _pn_export_common = _pn_export_tamil
                            _pn_export_family = str(_pn_export_candidate.get("family") or "").strip()
                            _pn_export_score = _pn_export_candidate.get("confidence")
                            _pn_export_score_text = (
                                f"{float(_pn_export_score) * 100:.1f}%"
                                if isinstance(_pn_export_score, (int, float)) else
                                ("கிடைக்கவில்லை" if language == "தமிழ்" else "Not available")
                            )
                            _pn_rank_text = (
                                f"பரிந்துரை {_pn_export_index}" if language == "தமிழ்"
                                else f"Suggestion {_pn_export_index}"
                            )
                            if language == "தமிழ்":
                                _pn_export_fact = (
                                    f"{_pn_rank_text}: {_pn_export_common} | "
                                    f"அறிவியல் பெயர்: {_pn_export_scientific} | "
                                    f"குடும்பம்: {_pn_export_family or 'கிடைக்கவில்லை'} | "
                                    f"பொருத்த மதிப்பெண்: {_pn_export_score_text}"
                                )
                            else:
                                _pn_export_fact = (
                                    f"{_pn_rank_text}: {_pn_export_common} | "
                                    f"Scientific name: {_pn_export_scientific} | "
                                    f"Family: {_pn_export_family or 'Not available'} | "
                                    f"Match score: {_pn_export_score_text}"
                                )
                            _v55_facts.append(_pn_export_fact)
                            if _pn_export_index == 1:
                                _v55_common = _pn_export_common
                                _v55_scientific = _pn_export_scientific
                        # Candidate family is already included beside each ranked suggestion.
                        _v55_family = ""

                if _v55_family:
                    _v55_facts = list(_v55_facts) if isinstance(_v55_facts, list) else [_v55_facts]
                    _v55_facts.append(
                        ("குடும்பம்: " if _v55_export_language == "தமிழ்" else "Family: ") + _v55_family
                    )

                _v55_facts = [
                    str(item).strip() for item in (_v55_facts or [])
                    if isinstance(item, str) and item.strip()
                ][:4]

                _v55_image = st.session_state.get("identification_image_bytes", b"")
                if _v55_common or _v55_scientific:
                    st.divider()
                    st.subheader(
                        "📤 தாவரத் தகவலைப் பகிரவும்"
                        if language == "தமிழ்"
                        else "📤 Share this plant information"
                    )
                    st.caption(
                        "படமாக அல்லது PDF ஆகப் பதிவிறக்கி பகிரலாம்."
                        if language == "தமிழ்"
                        else "Download a shareable plant card or PDF."
                    )
                    if (
                        provider == "Gemini"
                        and isinstance(result, dict)
                        and result.get("provider") != "PlantNet"
                        and _v55_export_language != language
                    ):
                        st.info(
                            "இந்த Gemini முடிவு அடையாளம் காணப்பட்ட மொழியிலேயே ஏற்றுமதி செய்யப்படுகிறது. முழுத் தமிழில் அறிக்கை பெற, தமிழைத் தேர்ந்தெடுத்து மீண்டும் அடையாளம் காணவும்."
                            if language == "தமிழ்" else
                            "This Gemini report stays in the language used during identification. To get a fully English report, select English and identify the plant again."
                        )

                    _v55_col1, _v55_col2 = st.columns(2)

                    with _v55_col1:
                        try:
                            _v55_png = _v55_make_plant_png(
                                _v55_image, _v55_common, _v55_scientific,
                                _v55_facts, _v55_safety, _v55_export_language, provider=provider
                            )
                            st.download_button(
                                "📷 PNG படம்" if language == "தமிழ்" else "📷 Download PNG",
                                data=_v55_png,
                                file_name="plant_explorer_card.png",
                                mime="image/png",
                                use_container_width=True
                            )
                        except Exception as _v55_png_exc:
                            try:
                                import traceback as _v55_traceback
                                st.session_state["_v55_png_diagnostic"] = {
                                    "type": type(_v55_png_exc).__name__[:120],
                                    "message": str(_v55_png_exc)[:1000],
                                    "traceback": _v55_traceback.format_exc()[:12000],
                                }
                            except Exception:
                                pass
                            logging.exception("V5.5 PNG export failed")
                            st.warning(
                                "PNG படத்தை உருவாக்க முடியவில்லை."
                                if language == "தமிழ்"
                                else "PNG image could not be generated."
                            )

                    with _v55_col2:
                        try:
                            _v55_pdf = _v55_make_plant_pdf(
                                _v55_image, _v55_common, _v55_scientific,
                                _v55_facts, _v55_safety, _v55_export_language, provider=provider
                            )
                            st.download_button(
                                "📄 PDF அறிக்கை" if language == "தமிழ்" else "📄 Download PDF",
                                data=_v55_pdf,
                                file_name="plant_explorer_report.pdf",
                                mime="application/pdf",
                                use_container_width=True
                            )
                        except Exception:
                            logging.exception("V5.5 PDF export failed")
                            st.warning(
                                "PDF அறிக்கையை உருவாக்க முடியவில்லை."
                                if language == "தமிழ்"
                                else "PDF report could not be generated."
                            )

                if st.session_state.get("_v55_png_diagnostic"):
                    try:
                        import hmac as _v55_hmac
                        _v55_diag_token = st.secrets.get("V55_DIAGNOSTIC_TOKEN", "")
                    except Exception:
                        _v55_diag_token = ""

                    if _v55_diag_token:
                        with st.expander("Admin: PNG export diagnostic"):
                            _v55_entered_token = st.text_input(
                                "Admin diagnostic token",
                                type="password",
                                key="_v55_diag_token_input"
                            )
                            if _v55_entered_token and _v55_hmac.compare_digest(
                                str(_v55_entered_token), str(_v55_diag_token)
                            ):
                                _v55_diag = st.session_state["_v55_png_diagnostic"]
                                st.write("Exception:", _v55_diag.get("type", "Unknown"))
                                st.write("Message:", _v55_diag.get("message", ""))
                                st.code(_v55_diag.get("traceback", ""), language="text")

            except Exception:
                logging.exception("V5.5 export preparation failed")
                st.info(
                    "பகிர்வு கோப்பைத் தயாரிக்க முடியவில்லை. பின்னர் முயற்சிக்கவும்."
                    if language == "தமிழ்"
                    else "The shareable files could not be prepared. Please try again later."
                )

        except Exception as e:
            logging.error("Plant identification provider failed (%s)", type(e).__name__)
            st.session_state["identification_error"] = True
            st.session_state["identification_error_provider"] = (
                st.session_state.get("identification_provider")
                or ("PlantNet" if plantnet_button else "Gemini")
            )
            st.session_state.pop("identification_result", None)
            st.session_state.pop("identification_provider", None)

    # Friendly provider-specific recovery; technical status details stay private.
    if st.session_state.get("identification_error"):
        failed_provider = st.session_state.get("identification_error_provider", "Gemini")
        st.subheader(
            "📷 Pl@ntNet முடிவு கிடைக்கவில்லை" if language == "தமிழ்" and failed_provider == "PlantNet"
            else "🌿 Gemini AI முடிவு கிடைக்கவில்லை" if language == "தமிழ்"
            else "📷 PlantNet result unavailable" if failed_provider == "PlantNet"
            else "🌿 Gemini AI result unavailable"
        )
        if failed_provider == "PlantNet":
            st.warning(
                "Pl@ntNet மூலம் இப்போது தாவரத்தை அடையாளம் காண முடியவில்லை. மீண்டும் முயற்சிக்கலாம்."
                if language == "தமிழ்"
                else "PlantNet identification is temporarily unavailable. You can retry this provider."
            )
            st.button(
                "📷 Pl@ntNet-ஐ மீண்டும் முயற்சிக்கவும்" if language == "தமிழ்" else "📷 Retry PlantNet",
                key="v5512_retry_plantnet",
                on_click=_v5515_queue_identification_retry,
                args=("PlantNet",)
            )
        else:
            st.warning(
                "Gemini AI மூலம் இப்போது தாவரத்தை ஆராய முடியவில்லை. மீண்டும் முயற்சிக்கலாம்."
                if language == "தமிழ்"
                else "Gemini AI analysis is temporarily unavailable. You can retry this provider."
            )
            st.button(
                "🌿 Gemini AI-யை மீண்டும் முயற்சிக்கவும்" if language == "தமிழ்" else "🌿 Retry Gemini AI",
                key="v5512_retry_gemini",
                on_click=_v5515_queue_identification_retry,
                args=("Gemini",)
            )

else:
    render_botanical_welcome_card()


# V5.5.37: scroll to the provider result start, not the app's global header.
if (
    st.session_state.get("identification_result") is not None
    or st.session_state.get("identification_error")
):
    st.components.v1.html(
        """
        <script>
        (() => {
            const scrollToResult = () => {
                try {
                    const doc = window.parent.document;
                    const target = doc.getElementById("v55-result-start");
                    if (target) {
                        target.scrollIntoView({block: "start", behavior: "instant"});
                    }
                } catch (_) {}
            };
            requestAnimationFrame(() => {
                scrollToResult();
                setTimeout(scrollToResult, 180);
                setTimeout(scrollToResult, 650);
            });
        })();
        </script>
        """,
        height=0,
        width=0
    )
