import os
import logging

from dotenv import load_dotenv
load_dotenv()

# Load secrets BEFORE initializing Azure clients.
from secrets_manager import load_azure_secrets
load_azure_secrets()

# Disable Azure VM and App Service resource detection.
os.environ["OTEL_EXPERIMENTAL_RESOURCE_DETECTORS"] = "otel"
os.environ["APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL"] = "true"
os.environ["OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED"] = "false"

# Initialize telemetry.
from telemetry import init_telemetry
init_telemetry()

# Import Azure clients AFTER secrets are loaded.
from azure.cosmos import CosmosClient
from azure.cosmos import exceptions
from azure.cosmos.exceptions import CosmosHttpResponseError
from azure.storage.blob import ContentSettings

#print("Storage account loaded:",
#      bool(os.getenv("AZURE_STORAGE_ACCOUNT")))

#print("Storage key loaded:",
#      bool(os.getenv("AZURE_STORAGE_KEY")))

#print("Storage container loaded:",
#      bool(os.getenv("AZURE_STORAGE_CONTAINER")))

import storage

# Other imports
import json
import tempfile
import threading
import wave
import subprocess
import requests
import re
import base64
import time
import statistics
import uuid

from io import BytesIO
from datetime import datetime, date, timedelta

from flask import Flask, request, jsonify, send_file, render_template
import azure.cognitiveservices.speech as speechsdk

# Remove OpenTelemetry logging handlers to prevent
# background-thread creation during Python shutdown.
root_logger = logging.getLogger()

for handler in root_logger.handlers[:]:

    if handler.__class__.__module__.startswith(
        "opentelemetry.instrumentation.logging"
    ):

        root_logger.removeHandler(handler)

        # Prevent logging.shutdown() from flushing this handler again.
        for handler_ref in logging._handlerList[:]:
            if handler_ref() is handler:
                logging._removeHandlerRef(handler_ref)

from opentelemetry import metrics, trace
from opentelemetry.trace import Status, StatusCode

class UnsupportedAudioFormat(Exception):
    pass
# --------------------------------------------------
# 1. ENVIRONMENT CONFIGURATION
# --------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)

# ============================================================
# AZURE COSMOS DB CONFIGURATION
# ============================================================

AZURE_COSMOS_ENDPOINT = os.getenv("AZURE_COSMOS_ENDPOINT")
AZURE_COSMOS_KEY = os.getenv("AZURE_COSMOS_KEY")
AZURE_COSMOS_DATABASE = os.getenv("AZURE_COSMOS_DATABASE")
AZURE_COSMOS_CONTAINER = os.getenv("AZURE_COSMOS_CONTAINER")

# ============================================================
# INITIALIZE AZURE CLIENTS
# ============================================================

cosmos_container = None


def initialize_azure_storage():

    global cosmos_container

    # Validate Cosmos DB configuration.
    if not all([
        AZURE_COSMOS_ENDPOINT,
        AZURE_COSMOS_KEY,
        AZURE_COSMOS_DATABASE,
        AZURE_COSMOS_CONTAINER
    ]):
        raise RuntimeError(
            "Azure Cosmos DB configuration is incomplete."
        )

    cosmos_client = CosmosClient(
        AZURE_COSMOS_ENDPOINT,
        credential=AZURE_COSMOS_KEY
    )

    database = cosmos_client.get_database_client(
        AZURE_COSMOS_DATABASE
    )

    cosmos_container = database.get_container_client(
        AZURE_COSMOS_CONTAINER
    )

    app.logger.info(
        "Azure Cosmos DB initialized successfully."
    )

    app.logger.info(
        "Azure Blob Storage client loaded successfully."
    )

# ============================================================
# MEMO STORAGE FUNCTIONS
# ============================================================

def upload_audio_to_blob(audio_bytes, blob_name, content_type):

    if storage.container_client is None:
        raise RuntimeError("Blob Storage is not initialized.")

    blob_client = storage.container_client.get_blob_client(
        blob_name
    )

    blob_client.upload_blob(
        audio_bytes,
        overwrite=True,
        content_settings=ContentSettings(
            content_type=content_type
        )
    )

    return blob_name

def save_memo_to_cosmos(memo):

    if cosmos_container is None:
        raise RuntimeError("Cosmos DB is not initialized.")

    if not memo.get("id"):
        raise ValueError("Memo must have a unique id.")

    try:
        result = cosmos_container.upsert_item(body=memo)

        app.logger.info(
            "Memo successfully saved. ID: %s",
            memo["id"]
        )

        return result

    except CosmosHttpResponseError as error:

        app.logger.exception(
            "Cosmos DB save failed. Status: %s. Details: %s",
            error.status_code,
            str(error)
        )

        raise

def get_memo_history(limit=20):

    if cosmos_container is None:
        raise RuntimeError("Cosmos DB is not initialized.")

    query = """
        SELECT * FROM c
        ORDER BY c.created_at DESC
    """

    try:
        app.logger.info(
            "Starting Cosmos history query. Container: %s",
            AZURE_COSMOS_CONTAINER
        )

        items = cosmos_container.query_items(
            query=query,
            enable_cross_partition_query=True,
            max_item_count=limit
        )

        results = list(items)[:limit]

        app.logger.info(
            "Cosmos history query completed. Returned %s documents.",
            len(results)
        )

        return results

    except CosmosHttpResponseError as error:

        app.logger.exception(
            "COSMOS HISTORY QUERY ERROR. Status: %s, Message: %s, Headers: %s",
            error.status_code,
            str(error),
            getattr(error, "headers", None)
        )

        raise


def get_memo_by_id(memo_id):

    if cosmos_container is None:
        raise RuntimeError("Cosmos DB is not initialized.")

    try:
        return cosmos_container.read_item(
            item=memo_id,
            partition_key=memo_id
        )

    except exceptions.CosmosResourceNotFoundError:
        return None

# ============================================================
# APPLICATION INSIGHTS METRICS AND TRACING
# ============================================================

meter = metrics.get_meter("meeting-minutes-bot")
tracer = trace.get_tracer("meeting-minutes-bot")

# In-memory session history
session_log = []
session_log_lock = threading.Lock()

# ------------------------------------------------------------
# CUSTOM METRIC INSTRUMENTS
# Use histograms for numeric measurements.
# ------------------------------------------------------------

stt_confidence_hist = meter.create_histogram(
    "stt_confidence"
)

stt_duration_hist = meter.create_histogram(
    "stt_duration_seconds"
)

stt_word_count_hist = meter.create_histogram(
    "stt_word_count"
)

entity_count_hist = meter.create_histogram(
    "language_entity_count"
)

keyphrase_count_hist = meter.create_histogram(
    "language_keyphrase_count"
)

sentiment_hist = meter.create_histogram(
    "language_sentiment"
)

tts_char_count_hist = meter.create_histogram(
    "tts_char_count"
)

stage_stt_hist = meter.create_histogram(
    "stage_stt_ms"
)

stage_language_hist = meter.create_histogram(
    "stage_language_ms"
)

stage_tts_hist = meter.create_histogram(
    "stage_tts_ms"
)

# ------------------------------------------------------------
# MEETING MINUTES BOT DOMAIN METRICS
# ------------------------------------------------------------

action_items_hist = meter.create_histogram(
    "action_items_per_meeting"
)

decisions_hist = meter.create_histogram(
    "decisions_per_meeting"
)

meetings_counter = meter.create_counter(
    "meetings_processed"
)

# ------------------------------------------------------------
# TIMING UTILITY
# ------------------------------------------------------------

def timed_stage(fn, *args, **kwargs):
    """Run a function and return its result and elapsed milliseconds."""

    start = time.perf_counter()

    result = fn(*args, **kwargs)

    elapsed_ms = (
        time.perf_counter() - start
    ) * 1000

    return result, elapsed_ms


# ------------------------------------------------------------
# EMIT PIPELINE METRICS
# ------------------------------------------------------------

def emit_pipeline_metrics(
    stt_result,
    lang_result,
    meeting_result,
    tts_result,
    stage_timings,
    audio_format
):
    """Send pipeline and Meeting Minutes Bot metrics to Azure."""

    attrs = {
        "audio_format": audio_format,
        "language": stt_result.get("language") or "unknown",
        "product": "meeting_minutes_bot"
    }

    # STT metrics
    confidence = stt_result.get("confidence")

    if isinstance(confidence, (int, float)):
        stt_confidence_hist.record(
            confidence,
            attrs
        )

    stt_duration_hist.record(
        stt_result.get("duration_seconds", 0),
        attrs
    )

    stt_word_count_hist.record(
        len(stt_result.get("transcript", "").split()),
        attrs
    )

    # Language metrics
    entity_count_hist.record(
        lang_result.get("entity_count", 0),
        attrs
    )

    keyphrase_count_hist.record(
        len(lang_result.get("key_phrases", [])),
        attrs
    )

    sentiment_label = (
        lang_result.get("sentiment", {})
        .get("sentiment", "neutral")
    )

    sentiment_map = {
        "positive": 1.0,
        "neutral": 0.0,
        "negative": -1.0
    }

    sentiment_hist.record(
        sentiment_map.get(sentiment_label, 0.0),
        attrs
    )

    # TTS metrics
    tts_char_count_hist.record(
        tts_result.get("char_count", 0),
        attrs
    )

    # Per-stage latency metrics
    stage_stt_hist.record(
        stage_timings.get("stt_ms", 0),
        attrs
    )

    stage_language_hist.record(
        stage_timings.get("language_ms", 0),
        attrs
    )

    stage_tts_hist.record(
        stage_timings.get("tts_ms", 0),
        attrs
    )

    # --------------------------------------------------------
    # MEETING MINUTES BOT DOMAIN METRICS
    # --------------------------------------------------------

    action_count = len(
        meeting_result.get("action_items", [])
    )

    decision_count = len(
        meeting_result.get("decisions", [])
    )

    action_items_hist.record(
        action_count,
        attrs
    )

    decisions_hist.record(
        decision_count,
        attrs
    )

    meetings_counter.add(
        1,
        attrs
    )

    # Print domain metrics in the terminal
    print("\n========== MEETING MINUTES BOT METRICS ==========")

    print(
        f"Action items per meeting: {action_count}"
    )

    print(
        f"Decisions per meeting: {decision_count}"
    )

    print(
        f"STT confidence: {confidence}"
    )

    print(
        f"STT duration: {stt_result.get('duration_seconds')} seconds"
    )

    print(
        f"Entity count: {lang_result.get('entity_count', 0)}"
    )

    print(
        f"Sentiment: {sentiment_label}"
    )

    print("=================================================\n")


# ------------------------------------------------------------
# PIPELINE EVENTS
# ------------------------------------------------------------

def emit_pipeline_event(
    stt_result=None,
    lang_result=None,
    meeting_result=None,
    audio_format=None,
    success=True,
    error_stage=None,
    error_msg=None
):
    """Attach pipeline outcome information to the current request span."""

    span = trace.get_current_span()

    if not span.is_recording():
        return

    if success:

        action_count = len(
            meeting_result.get("action_items", [])
        )

        decision_count = len(
            meeting_result.get("decisions", [])
        )

        span.add_event(
            "pipeline_completed",
            {
                "stt.confidence": (
                    stt_result.get("confidence")
                    if stt_result.get("confidence") is not None
                    else -1.0
                ),
                "stt.language": (
                    stt_result.get("language") or "unknown"
                ),
                "entities.count": lang_result.get(
                    "entity_count", 0
                ),
                "action_items.count": action_count,
                "decisions.count": decision_count,
                "audio.format": audio_format or "unknown"
            }
        )

        span.set_attribute(
            "event.name",
            "pipeline_completed"
        )

        span.set_attribute(
            "action_items.count",
            action_count
        )

        span.set_attribute(
            "decisions.count",
            decision_count
        )

    else:

        span.add_event(
            "pipeline_error",
            {
                "error.stage": error_stage or "unknown",
                "error.message": str(error_msg or "Unknown error")
            }
        )

        span.set_attribute(
            "event.name",
            "pipeline_error"
        )

        span.set_attribute(
            "error.stage",
            error_stage or "unknown"
        )

        span.record_exception(
            Exception(str(error_msg or "Unknown error"))
        )


# ------------------------------------------------------------
# LOG EACH SUCCESSFUL MEETING
# ------------------------------------------------------------

def log_pipeline_call(
    stt_result,
    lang_result,
    meeting_result,
    stage_timings
):
    """Save meeting metrics for the telemetry-summary endpoint."""

    entry = {
        "confidence": stt_result.get("confidence"),
        "language": stt_result.get("language"),
        "entity_count": lang_result.get("entity_count", 0),
        "sentiment": (
            lang_result.get("sentiment", {})
            .get("sentiment", "neutral")
        ),
        "action_items": len(
            meeting_result.get("action_items", [])
        ),
        "decisions": len(
            meeting_result.get("decisions", [])
        ),
        "stt_ms": round(stage_timings.get("stt_ms", 0), 2),
        "language_ms": round(
            stage_timings.get("language_ms", 0), 2
        ),
        "action_ms": round(
            stage_timings.get("action_ms", 0), 2
        ),
        "tts_ms": round(stage_timings.get("tts_ms", 0), 2),
        "timestamp": datetime.utcnow().isoformat() + "Z"
    }

    with session_log_lock:
        session_log.append(entry)

    return entry

# ============================================================
# 1. CONFIGURATION
# ============================================================
# Maximum upload size: 25 MB
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY")
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION")

AZURE_LANGUAGE_KEY = os.getenv("AZURE_LANGUAGE_KEY")
AZURE_LANGUAGE_ENDPOINT = os.getenv("AZURE_LANGUAGE_ENDPOINT")

# Supported candidate languages for automatic detection
SUPPORTED_LANGUAGES = [
    "en-US",
    "es-ES",
    "fr-FR",
    "de-DE"
]

ALLOWED_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".webm",
    ".ogg",
    ".opus",
    ".m4a",
    ".aac"
}

LANGUAGE_API_VERSION = "2023-04-01"


# ============================================================
# 2. AUDIO CONVERSION
# ============================================================

def check_ffmpeg():
    """Verify FFmpeg is installed and accessible."""

    try:
        subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=10
        )

    except (FileNotFoundError, subprocess.CalledProcessError):
        raise RuntimeError(
            "FFmpeg is not installed or configured correctly."
        )

    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "FFmpeg availability check timed out."
        )


# --------------------------------------------------
# 3. AUDIO CONVERSION
# --------------------------------------------------


def convert_to_wav(input_path, output_path):
    """
    Convert audio into 16 kHz, 16-bit, mono PCM WAV.
    """


    check_ffmpeg()


    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i", input_path,
                "-vn",
                "-acodec", "pcm_s16le",
                "-ar", "16000",
                "-ac", "1",
                output_path
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120
        )


    except subprocess.TimeoutExpired:
        raise TimeoutError("Audio conversion timed out.")


    except subprocess.CalledProcessError as error:
        raise UnsupportedAudioFormat(
            "Invalid or unsupported audio file."
        ) from error


    # Validate converted WAV
    try:
        with wave.open(output_path, "rb") as audio:


            if audio.getnchannels() != 1:
                raise ValueError("Audio must be mono.")


            if audio.getframerate() != 16000:
                raise ValueError("Audio must be 16 kHz.")


            if audio.getsampwidth() != 2:
                raise ValueError("Audio must be 16-bit PCM.")


            if audio.getnframes() == 0:
                raise ValueError("Audio recording is empty.")


    except (wave.Error, EOFError) as error:
        raise ValueError(
            "Failed to validate converted WAV audio."
        ) from error


    return output_path

def ticks_to_seconds(value):
    """Convert Azure 100-nanosecond ticks into seconds."""

    try:
        return int(value) / 10_000_000
    except (TypeError, ValueError):
        return 0.0

# ============================================================
# AZURE SPEECH-TO-TEXT TRANSCRIPTION
# ============================================================



def transcribe_audio(audio_path):

    if not AZURE_SPEECH_KEY or not AZURE_SPEECH_REGION:
        raise RuntimeError("Azure Speech credentials are missing.")

    speech_config = speechsdk.SpeechConfig(
        subscription=AZURE_SPEECH_KEY,
        region=AZURE_SPEECH_REGION
    )

    speech_config.output_format = speechsdk.OutputFormat.Detailed

    auto_detect_config = (
        speechsdk.languageconfig.AutoDetectSourceLanguageConfig(
            languages=SUPPORTED_LANGUAGES
        )
    )

    audio_config = speechsdk.audio.AudioConfig(
        filename=audio_path
    )

    recognizer = speechsdk.SpeechRecognizer(
        speech_config=speech_config,
        auto_detect_source_language_config=auto_detect_config,
        audio_config=audio_config
    )

    results = []
    error_messages = []
    detected_language = None

    finished_event = threading.Event()

    def recognized_callback(evt):

        nonlocal detected_language

        if evt.result.reason != speechsdk.ResultReason.RecognizedSpeech:
            return

        if not evt.result.text.strip():
            return

        try:
            language_result = (
                speechsdk.AutoDetectSourceLanguageResult(evt.result)
            )

            if language_result.language:
                detected_language = language_result.language

        except Exception:
            pass

        words = []

        # Extract detailed word-level recognition results.
        try:
            detailed_result = json.loads(evt.result.json)

            nbest = detailed_result.get("NBest", [])

            if nbest:
                for word in nbest[0].get("Words", []):

                    words.append({
                        "word": word.get("Word"),
                        "offset": round(
                            ticks_to_seconds(word.get("Offset", 0)),
                            3
                        ),
                        "duration": round(
                            ticks_to_seconds(word.get("Duration", 0)),
                            3
                        ),
                        "confidence": word.get("Confidence")
                    })

        except (ValueError, TypeError, KeyError):
            pass

        results.append({
            "text": evt.result.text,
            "offset": ticks_to_seconds(evt.result.offset),
            "duration": ticks_to_seconds(evt.result.duration),
            "words": words
        })

    def canceled_callback(evt):

        error_messages.append(
            evt.result.error_details or
            "Speech recognition was canceled."
        )

        finished_event.set()

    def session_stopped_callback(evt):
        finished_event.set()

    recognizer.recognized.connect(recognized_callback)
    recognizer.canceled.connect(canceled_callback)
    recognizer.session_stopped.connect(session_stopped_callback)

    try:

        # Start continuous recognition asynchronously.
        recognizer.start_continuous_recognition_async().get()

        if not finished_event.wait(timeout=3600):
            raise TimeoutError(
                "Speech recognition exceeded the one-hour timeout."
            )

    finally:

        try:
            recognizer.stop_continuous_recognition_async().get()
        except Exception:
            pass

    if error_messages:
        raise RuntimeError("; ".join(error_messages))

    if not results:
        raise ValueError("No speech could be detected.")

    transcript = " ".join(
        item["text"] for item in results
    )

    words = [
        word
        for segment in results
        for word in segment["words"]
    ]

    duration = max(
        (
            segment["offset"] + segment["duration"]
            for segment in results
        ),
        default=0
    )

    available_confidences = [
        word["confidence"]
        for word in words
        if isinstance(word.get("confidence"), (int, float))
    ]

    average_confidence = (
        round(
            sum(available_confidences) /
            len(available_confidences),
            3
        )
        if available_confidences
        else None
    )

    return {
        "transcript": transcript,
        "language": detected_language,
        "duration_seconds": round(duration, 2),
        "confidence": average_confidence,
        "words": words,
        "segments": results
    }


def synthesize(text):

    if not AZURE_SPEECH_KEY or not AZURE_SPEECH_REGION:
        raise RuntimeError("Azure Speech credentials are missing.")

    if not text or not text.strip():
        raise ValueError("Cannot synthesize empty text.")

    speech_config = speechsdk.SpeechConfig(
        subscription=AZURE_SPEECH_KEY,
        region=AZURE_SPEECH_REGION
    )

    # Azure Neural TTS voice
    speech_config.speech_synthesis_voice_name = "en-US-JennyNeural"

    # Required MP3 output format
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz32KBitRateMonoMp3
    )

    # Generate audio in memory rather than playing through a speaker
    synthesizer = speechsdk.SpeechSynthesizer(
        speech_config=speech_config,
        audio_config=None
    )

    result = synthesizer.speak_text_async(text).get()

    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        raise RuntimeError(
            f"Speech synthesis failed: {result.reason}"
        )

    audio_bytes = result.audio_data

    if not audio_bytes:
        raise RuntimeError("Azure returned empty audio data.")

    return {
        "char_count": len(text),
        "audio_size_bytes": len(audio_bytes),
        "audio_base64": base64.b64encode(
            audio_bytes
        ).decode("utf-8"),
        "audio_format": "mp3"
    }


def save_tts_audio_to_blob(audio_bytes, memo_id):

    if storage.container_client is None:
        raise RuntimeError("Azure Blob Storage is not initialized.")

    audio_filename = f"summary-audio/{memo_id}.mp3"

    blob_client = storage.container_client.get_blob_client(
        audio_filename
    )

    blob_client.upload_blob(
        audio_bytes,
        overwrite=True,
        content_settings=ContentSettings(
            content_type="audio/mpeg"
        )
    )

    return audio_filename

def build_meeting_summary(lang_result, meeting_results):

    return generate_written_summary(
        lang_result,
        meeting_results
    )

# ============================================================
# AZURE LANGUAGE SERVICES
# ============================================================


def analyze_text(text):

    if not AZURE_LANGUAGE_KEY or not AZURE_LANGUAGE_ENDPOINT:
        raise RuntimeError("Azure Language credentials are missing.")

    if not text or not text.strip():
        raise ValueError("Cannot analyze empty text.")

    endpoint = AZURE_LANGUAGE_ENDPOINT.rstrip("/")

    headers = {
        "Ocp-Apim-Subscription-Key": AZURE_LANGUAGE_KEY,
        "Content-Type": "application/json"
    }

    document = {
        "id": "1",
        "language": "en",
        "text": text[:5000]
    }

    analysis_url = (
        endpoint +
        "/language/:analyze-text?api-version=" +
        LANGUAGE_API_VERSION
    )

    def call_language_api(payload):

        response = requests.post(
            analysis_url,
            headers=headers,
            json=payload,
            timeout=60
        )

        response.raise_for_status()

        return response.json()

    # ------------------------------------------------
    # 1. SENTIMENT ANALYSIS
    # ------------------------------------------------

    sentiment_data = call_language_api({
        "kind": "SentimentAnalysis",
        "analysisInput": {
            "documents": [document]
        },
        "parameters": {
            "opinionMining": True
        }
    })

    sentiment_documents = sentiment_data.get(
        "results", {}
    ).get("documents", [])

    sentiment_result = {}

    if sentiment_documents:

        result = sentiment_documents[0]

        sentiment_result = {
            "sentiment": result.get("sentiment"),
            "confidence_scores": result.get(
                "confidenceScores", {}
            ),
            "sentences": result.get("sentences", [])
        }

    # ------------------------------------------------
    # 2. KEY PHRASE EXTRACTION
    # ------------------------------------------------

    keyphrase_data = call_language_api({
        "kind": "KeyPhraseExtraction",
        "analysisInput": {
            "documents": [document]
        },
        "parameters": {}
    })

    keyphrase_documents = keyphrase_data.get(
        "results", {}
    ).get("documents", [])

    key_phrases = []

    if keyphrase_documents:
        key_phrases = keyphrase_documents[0].get(
            "keyPhrases", []
        )

    # ------------------------------------------------
    # 3. NAMED ENTITY RECOGNITION
    # ------------------------------------------------

    ner_data = call_language_api({
        "kind": "EntityRecognition",
        "analysisInput": {
            "documents": [document]
        },
        "parameters": {
            "loggingOptOut": True
        }
    })

    ner_documents = ner_data.get(
        "results", {}
    ).get("documents", [])

    entities = []

    if ner_documents:

        for entity in ner_documents[0].get("entities", []):

            entities.append({
                "text": entity.get("text"),
                "category": entity.get("category"),
                "subcategory": entity.get("subcategory"),
                "confidence_score": entity.get("confidenceScore"),
                "offset": entity.get("offset"),
                "length": entity.get("length")
            })

    # Group entities into useful frontend categories.
    named_entities = {
        "people": [],
        "places": [],
        "organizations": [],
        "dates_and_times": [],
        "quantities": [],
        "other": []
    }

    category_mapping = {
        "Person": "people",
        "Location": "places",
        "Organization": "organizations",
        "DateTime": "dates_and_times",
        "Quantity": "quantities"
    }

    for entity in entities:

        category = entity.get("category")

        target = category_mapping.get(category, "other")

        named_entities[target].append(entity)

    return {
        "sentiment": sentiment_result,
        "key_phrases": key_phrases,
        "named_entities": named_entities,
        "entity_count": len(entities)
    }

# ============================================================
# MEETING MINUTES ANALYSIS
# ============================================================

def extract_meeting_details(text):
    """
    Extract meeting decisions, action items and scheduled meetings.

    Supports:
    - Decisions and agreements.
    - Individual action items and owners.
    - Due dates.
    - Scheduled meetings.
    - Dates with or without years.
    - Times such as 2 PM, 2:00 PM and 14:00.
    - Meeting dates and times separated by punctuation.
    - Prevents meetings from becoming action items.
    """

    decisions = []
    action_items = []
    meetings = []

    if not text or not text.strip():
        return {
            "decisions": [],
            "action_items": [],
            "action_item_count": 0,
            "meetings": []
        }

    current_year = datetime.now().year

    months = (
        r"January|February|March|April|May|June|July|August|"
        r"September|October|November|December"
    )

    # ------------------------------------------------
    # DATE EXTRACTION
    # ------------------------------------------------

    
    def extract_date(value):

        if not value:
            return None

        # Handle relative weekdays, such as "next Thursday".
        weekday_match = re.search(
            r"\b(next|this)\s+"
            r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b",
            value,
            re.IGNORECASE
        )

        if weekday_match:

            prefix, weekday_name = weekday_match.groups()

            weekdays = {
                "monday": 0,
                "tuesday": 1,
                "wednesday": 2,
                "thursday": 3,
                "friday": 4,
                "saturday": 5,
                "sunday": 6
            }

            today = datetime.now().date()
            target_day = weekdays[weekday_name.lower()]

            days_ahead = (target_day - today.weekday()) % 7

            if prefix.lower() == "next" and days_ahead == 0:
                days_ahead = 7

            if prefix.lower() == "this" and days_ahead == 0:
                days_ahead = 0

            parsed = today + timedelta(days=days_ahead)

            return parsed.strftime("%Y-%m-%d")

        # Handle calendar dates.
        match = re.search(
            rf"\b({months})\s+(\d{{1,2}})"
            rf"(?:st|nd|rd|th)?"
            rf"(?:,?\s+(\d{{4}}))?\b",
            value,
            re.IGNORECASE
        )

        if not match:
            return None

        month_name, day, year = match.groups()

        year = int(year) if year else current_year

        try:
            parsed = datetime.strptime(
                f"{month_name} {day} {year}",
                "%B %d %Y"
            )

            return parsed.strftime("%Y-%m-%d")

        except ValueError:
            return None


    # ------------------------------------------------
    # TIME EXTRACTION
    # ------------------------------------------------

    def normalize_time(value):

        if not value:
            return None

        value = value.strip().upper()

        formats = [
            "%I:%M %p",
            "%I %p",
            "%I:%M%p",
            "%I%p",
            "%H:%M"
        ]

        for fmt in formats:

            try:
                parsed = datetime.strptime(value, fmt)

                return parsed.strftime(
                    "%I:%M%p"
                ).lstrip("0")

            except ValueError:
                continue

        return None

    # ------------------------------------------------
    # NORMALIZE SENTENCES
    # ------------------------------------------------

    sentences = re.split(
        r'(?<=[.!?])\s+',
        text.strip()
    )

    normalized_sentences = []

    for sentence in sentences:

        sentence = sentence.strip()

        if not sentence:
            continue

        # Join sentence fragments containing meeting
        # times or continuation phrases.

        if re.match(
            r'^(At)\s+\d{1,2}(?::\d{2})?\s*(?:AM|PM)',
            sentence,
            re.IGNORECASE
        ):

            if normalized_sentences:

                normalized_sentences[-1] += (
                    " " + sentence
                )

                continue

        normalized_sentences.append(sentence)

    # ------------------------------------------------
    # MEETING EXTRACTION
    # ------------------------------------------------

    meeting_patterns = [

        # Example:
        # We agreed to hold a progress review on December 17.
        rf"\b(?:hold|schedule|have)\s+"
        rf"(?:a\s+)?(?:progress|planning|project)\s+"
        rf"(?:review|meeting)\s+on\s+"
        rf"({months}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"
        rf"[\s,.]*(?:at\s+)?"
        rf"(\d{{1,2}}(?::\d{{2}})?\s*(?:AM|PM))?",

        # Example:
        # We will meet again on November 23.
        # At 2:00 PM to review progress.

        rf"\b(?:we\s+)?(?:will\s+)?meet\s+"
        rf"(?:again\s+)?on\s+"
        rf"({months}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"
        rf"[\s,.]*(?:at\s+)?"
        rf"(\d{{1,2}}(?::\d{{2}})?\s*(?:AM|PM))?",

        # Example:
        # The next meeting is scheduled for November 23 at 2 PM.

        rf"\b(?:next\s+)?meeting\s+(?:is\s+)?"
        rf"(?:scheduled\s+)?for\s+"
        rf"({months}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"
        rf"[\s,.]*(?:at\s+)?"
        rf"(\d{{1,2}}(?::\d{{2}})?\s*(?:AM|PM))?",

        # Example:
        # We are meeting November 23 at 14:00.

        rf"\b(?:we\s+are\s+)?meeting\s+"
        rf"(?:again\s+)?on?\s*"
        rf"({months}\s+\d{{1,2}}"
        rf"(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"
        rf"[\s,.]*(?:at\s+)?"
        rf"(\d{{1,2}}(?::\d{{2}})?\s*(?:AM|PM))?"
    ]

    meeting_sentences = set()

    for sentence in normalized_sentences:

        for pattern in meeting_patterns:

            match = re.search(
                pattern,
                sentence,
                re.IGNORECASE
            )

            if not match:
                continue

            meeting_date = extract_date(
                match.group(1)
            )

            meeting_time = normalize_time(
                match.group(2)
            )

            if meeting_date:

                # Extract meeting description where possible.

                description_match = re.search(
                    r"(?:to|for)\s+(.+)",
                    sentence,
                    re.IGNORECASE
                )

                if description_match:

                    description = (
                        description_match.group(1)
                        .strip()
                        .rstrip(". ")
                    )

                else:

                    description = (
                        "Review everyone's progress."
                    )

                meetings.append({

                    "title": "Team Progress Review",

                    "date": meeting_date,

                    "time": meeting_time,

                    "description": description

                })

                meeting_sentences.add(sentence)

            break

    # ------------------------------------------------
    # DECISION EXTRACTION
    # ------------------------------------------------

    decision_patterns = [

        r"\bdecided to\b",

        r"\bdecided that\b",

        r"\bapproved\b",

        r"\bthe team agreed\b",

        r"\bthe team decided\b",

        r"\bwe agreed\b",

        r"\bit was agreed\b",

        # Recognize project decisions.
        r"\b(?:we|the team)\s+will\s+"
        r"(?:use|adopt|choose|select)\b",

        r"\b(?:we|the team)\s+have\s+"
        r"(?:chosen|selected|decided)\b"

    ]

    decision_sentences = set()

    for sentence in normalized_sentences:

        if sentence in meeting_sentences:
            continue

        if any(
            re.search(
                pattern,
                sentence,
                re.IGNORECASE
            )
            for pattern in decision_patterns
        ):

            decisions.append({
                "description": sentence.rstrip(". ")
            })

            decision_sentences.add(sentence)

   
    # ------------------------------------------------
    # ACTION ITEM EXTRACTION
    # ------------------------------------------------

    # Find shared deadlines for individual tasks.
    shared_deadline = None

    for sentence in normalized_sentences:

        if re.search(
            r"\b(individual sections|all sections|"
            r"these tasks|their tasks)\b",
            sentence,
            re.IGNORECASE
        ):

            shared_deadline = extract_date(sentence)

            if shared_deadline:
                break

    # Match multiple owners and action verbs in one sentence.
    action_pattern = re.compile(
        r"\b(I|we|the team|[A-Z][a-z]+)\s+"
        r"(will|agreed to|is responsible for|"
        r"was assigned to|needs to|should)\s+",
        re.IGNORECASE
    )

    owner_mapping = {
        "i": "You",
        "we": "Team",
        "the team": "Team"
    }

    for sentence in normalized_sentences:

        # Skip scheduled meetings and decisions.
        if sentence in meeting_sentences:
            continue

        if sentence in decision_sentences:
            continue

        matches = list(action_pattern.finditer(sentence))

        if not matches:
            continue

        for index, match in enumerate(matches):

            owner = match.group(1).strip()

            owner = owner_mapping.get(
                owner.lower(),
                owner.title()
            )

            # Stop this task when the next person's action begins.
            if index + 1 < len(matches):
                task_end = matches[index + 1].start()
            else:
                task_end = len(sentence)

            task = sentence[match.end():task_end].strip()

            # Remove trailing punctuation and connectors.
            task = re.sub(
                r"[\s,;:]+$",
                "",
                task
            )

            task = task.rstrip(". ")

            if not task:
                continue

            # Use an explicitly stated date first.
            # Otherwise, use a shared individual-task deadline.
            due_date = (
                extract_date(sentence)
                or shared_deadline
            )

            # Remove an explicit due date from the task description.
            task = re.sub(
                rf"\s+by\s+({months}\s+\d{{1,2}}"
                rf"(?:st|nd|rd|th)?"
                rf"(?:,?\s+\d{{4}})?)",
                "",
                task,
                flags=re.IGNORECASE
            ).strip()

            task = re.sub(
                r"\s+by\s+(?:next|this)\s+"
                r"(?:Monday|Tuesday|Wednesday|Thursday|"
                r"Friday|Saturday|Sunday)",
                "",
                task,
                flags=re.IGNORECASE
            ).strip()

            action_items.append({

                "task": task,

                "owner": owner,

                "due_date": due_date or "Not specified",

                "status": "pending"

            })

    # ------------------------------------------------
    # REMOVE DUPLICATE MEETINGS
    # ------------------------------------------------

    unique_meetings = []

    seen_meetings = set()

    for meeting in meetings:

        meeting_key = (

            meeting["date"],

            meeting["time"]

        )

        if meeting_key not in seen_meetings:

            seen_meetings.add(meeting_key)

            unique_meetings.append(meeting)

    # ------------------------------------------------
    # RETURN RESULTS
    # ------------------------------------------------

    return {

        "decisions": decisions,

        "action_items": action_items,

        "action_item_count": len(action_items),

        "meetings": unique_meetings

    }

# ============================================================
# MEETING MINUTES EXPORT GENERATION
# ============================================================

def escape_markdown(text):
    """Prevent special Markdown characters from breaking output."""
    return str(text or "").replace("\n", " ").strip()


def generate_markdown_export(decisions, action_items):
    """
    Generate a downloadable Markdown meeting minutes document.
    Includes decisions, action items, owners, due dates and status.
    """

    lines = [
        "# Meeting Minutes",
        "",
        f"**Generated:** {datetime.now().strftime('%B %d, %Y %H:%M')}",
        "",
        "---",
        "",
        "## Decisions",
        ""
    ]

    if decisions:
        for index, decision in enumerate(decisions, 1):
            description = escape_markdown(
                decision.get("description", "")
            )
            lines.append(f"{index}. {description}")
    else:
        lines.append("No decisions identified.")

    lines.extend([
        "",
        "## Action Items",
        ""
    ])

    if action_items:
        lines.extend([
            "| # | Task | Owner | Due Date | Status |",
            "|---|---|---|---|---|"
        ])

        for index, item in enumerate(action_items, 1):
            task = escape_markdown(item.get("task", ""))
            owner = escape_markdown(item.get("owner", "Unassigned"))
            due_date = escape_markdown(
                item.get("due_date", "Not specified")
            )
            status = escape_markdown(
                item.get("status", "pending")
            )

            # Escape Markdown table separators.
            task = task.replace("|", r"\|")
            owner = owner.replace("|", r"\|")
            due_date = due_date.replace("|", r"\|")
            status = status.replace("|", r"\|")

            lines.append(
                f"| {index} | {task} | {owner} | "
                f"{due_date} | {status} |"
            )

    else:
        lines.append("No action items identified.")

    lines.extend([
        "",
        "---",
        "",
        f"**Total Decisions:** {len(decisions)}",
        f"**Total Action Items:** {len(action_items)}",
        "",
        "Generated by Meeting Minutes Bot."
    ])

    return "\n".join(lines)


def escape_ics(text):
    """Escape text according to iCalendar text rules."""

    text = str(text or "")

    return (
        text.replace("\\", "\\\\")
        .replace(";", r"\;")
        .replace(",", r"\,")
        .replace("\r\n", r"\n")
        .replace("\n", r"\n")
        .replace("\r", r"\n")
    )


def parse_ics_due_date(value):
    """
    Parse supported due-date formats.

    Supports:
    - YYYY-MM-DD
    - January 15
    - January 15, 2027
    - January 15th
    - January 15th, 2027

    Dates without a year use the current year.
    """

    if not value or value == "Not specified":
        return None

    value = str(value).strip()

    # Remove ordinal suffixes: 1st, 2nd, 3rd, 10th, etc.
    value = re.sub(
        r"(\d{1,2})(st|nd|rd|th)",
        r"\1",
        value,
        flags=re.IGNORECASE
    )

    formats = [
        "%Y-%m-%d",
        "%B %d, %Y",
        "%B %d"
    ]

    for date_format in formats:
        try:
            parsed = datetime.strptime(value, date_format)

            if date_format == "%B %d":
                parsed = parsed.replace(
                    year=datetime.now().year
                )

            return parsed.date()

        except ValueError:
            continue

    return None


def generate_ics_export(decisions, action_items, meetings=None):
    """
    Generate a Google Calendar-compatible ICS file.

    Exports:
    - Action item deadlines as all-day VEVENT entries.
    - Scheduled meetings as timed VEVENT entries.
    - Meetings without times as all-day events.

    All entries use VEVENT for compatibility with
    standard calendar event imports.
    """

    meetings = meetings or []
    decisions = decisions or []
    action_items = action_items or []

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Meeting Minutes Bot//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Meeting Minutes"
    ]

    created = datetime.utcnow().strftime(
        "%Y%m%dT%H%M%SZ"
    )

    # ------------------------------------------------
    # DECISION CONTEXT
    # ------------------------------------------------

    decision_text = "\n".join(
        decision.get("description", "")
        for decision in decisions
        if isinstance(decision, dict)
    )

    # ------------------------------------------------
    # ACTION ITEMS AS ALL-DAY EVENTS
    # ------------------------------------------------

    for item in action_items:

        task = item.get(
            "task",
            "Untitled task"
        )

        owner = item.get(
            "owner",
            "Unassigned"
        )

        due_date = item.get(
            "due_date",
            "Not specified"
        )

        status = item.get(
            "status",
            "pending"
        )

        parsed_date = parse_ics_due_date(
            due_date
        )

        if not parsed_date:
            continue

        next_day = parsed_date + timedelta(days=1)

        uid = (
            str(uuid.uuid4()) +
            "@meetingminutesbot"
        )

        description = (
            f"Owner: {owner}\n"
            f"Status: {status}\n"
            f"Decision context: {decision_text}"
        )

        lines.extend([

            "BEGIN:VEVENT",

            f"UID:{uid}",

            f"DTSTAMP:{created}",

            f"DTSTART;VALUE=DATE:{parsed_date.strftime('%Y%m%d')}",

            f"DTEND;VALUE=DATE:{next_day.strftime('%Y%m%d')}",

            f"SUMMARY:{escape_ics(task)}",

            f"DESCRIPTION:{escape_ics(description)}",

            "CATEGORIES:Action Item",

            "END:VEVENT"

        ])

    # ------------------------------------------------
    # MEETINGS AS CALENDAR EVENTS
    # ------------------------------------------------

    for meeting in meetings:

        meeting_date = meeting.get("date")

        meeting_time = meeting.get("time")

        if not meeting_date:
            continue

        try:

            parsed_date = datetime.strptime(
                meeting_date,
                "%Y-%m-%d"
            )

        except ValueError:
            continue

        uid = (
            str(uuid.uuid4()) +
            "@meetingminutesbot"
        )

        title = meeting.get(
            "title",
            "Team Meeting"
        )

        description = meeting.get(
            "description",
            "Scheduled meeting."
        )

        # ------------------------------------------------
        # ALL-DAY MEETING
        # ------------------------------------------------

        if not meeting_time:

            next_day = parsed_date + timedelta(days=1)

            lines.extend([

                "BEGIN:VEVENT",

                f"UID:{uid}",

                f"DTSTAMP:{created}",

                f"DTSTART;VALUE=DATE:{parsed_date.strftime('%Y%m%d')}",

                f"DTEND;VALUE=DATE:{next_day.strftime('%Y%m%d')}",

                f"SUMMARY:{escape_ics(title)}",

                f"DESCRIPTION:{escape_ics(description)}",

                "CATEGORIES:Meeting",

                "END:VEVENT"

            ])

            continue

        # ------------------------------------------------
        # TIMED MEETING
        # ------------------------------------------------

        parsed_datetime = parse_meeting_datetime(
            meeting_date,
            meeting_time
        )

        if not parsed_datetime:
            continue

        end_datetime = (
            parsed_datetime + timedelta(hours=1)
        )

        start = parsed_datetime.strftime(
            "%Y%m%dT%H%M%S"
        )

        end = end_datetime.strftime(
            "%Y%m%dT%H%M%S"
        )

        lines.extend([

            "BEGIN:VEVENT",

            f"UID:{uid}",

            f"DTSTAMP:{created}",

            f"DTSTART:{start}",

            f"DTEND:{end}",

            f"SUMMARY:{escape_ics(title)}",

            f"DESCRIPTION:{escape_ics(description)}",

            "CATEGORIES:Meeting",

            "END:VEVENT"

        ])

    # ------------------------------------------------
    # CLOSE CALENDAR
    # ------------------------------------------------

    lines.append("END:VCALENDAR")

    return "\r\n".join(lines) + "\r\n"

# ============================================================
# MEETING MINUTES EXPORT API
# ============================================================

def get_export_data():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        raise ValueError("A JSON request body is required.")

    decisions = data.get("decisions", [])
    action_items = data.get("action_items", [])
    meetings = data.get("meetings", [])

    if not all(isinstance(x, list) for x in [
        decisions, action_items, meetings
    ]):
        raise ValueError("Decisions, action items and meetings must be lists.")

    for collection in [decisions, action_items, meetings]:
        if not all(isinstance(item, dict) for item in collection):
            raise ValueError("Each item must be a JSON object.")

    return decisions, action_items, meetings

@app.route("/export/markdown", methods=["POST"])
def export_markdown():

    try:
        decisions, action_items, meetings = get_export_data()

        markdown_content = generate_markdown_export(
            decisions,
            action_items
        )

        file_data = BytesIO(
            markdown_content.encode("utf-8")
        )

        return send_file(
            file_data,
            mimetype="text/markdown",
            as_attachment=True,
            download_name="meeting_minutes.md"
        )

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    except Exception as error:
        app.logger.exception("Markdown export failed.")

        return jsonify({
            "success": False,
            "error": "Could not generate Markdown export."
        }), 500


@app.route("/export/ics", methods=["POST"])
def export_ics():

    try:
        decisions, action_items, meetings = get_export_data()

        ics_content = generate_ics_export(
            decisions,
            action_items,
            meetings
        )

        file_data = BytesIO(ics_content.encode("utf-8"))

        return send_file(
            file_data,
            mimetype="text/calendar; charset=utf-8",
            as_attachment=True,
            download_name="meeting_minutes.ics"
        )

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    except Exception:
        app.logger.exception("Calendar export failed.")

        return jsonify({
            "success": False,
            "error": "Could not generate calendar export."
        }), 500

def parse_meeting_datetime(meeting_date, meeting_time):

    if not meeting_date or not meeting_time:
        return None

    formats = [
        "%Y-%m-%d %I:%M%p",
        "%Y-%m-%d %I%p",
        "%Y-%m-%d %I:%M %p",
        "%Y-%m-%d %I %p"
    ]

    for fmt in formats:
        try:
            return datetime.strptime(
                f"{meeting_date} {meeting_time.strip().upper()}",
                fmt
            )
        except ValueError:
            continue

    return None


def process_audio_upload(uploaded_file):

    if uploaded_file is None or not uploaded_file.filename:
        raise ValueError("Please upload an audio file.")

    original_filename = uploaded_file.filename

    # Extract and validate extension
    extension = os.path.splitext(
        original_filename
    )[1].lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise UnsupportedAudioFormat("Unsupported audio format.")

    input_path = None
    wav_path = None

    try:

        # -----------------------------------------
        # STEP 1: SAVE ORIGINAL AUDIO
        # -----------------------------------------

        with tempfile.NamedTemporaryFile(
            suffix=extension,
            delete=False
        ) as temp_input:

            input_path = temp_input.name
            uploaded_file.save(input_path)

        if os.path.getsize(input_path) == 0:
            raise ValueError("The uploaded audio file is empty.")

        # -----------------------------------------
        # STEP 2: CREATE TEMPORARY WAV FILE
        # -----------------------------------------

        with tempfile.NamedTemporaryFile(
            suffix=".wav",
            delete=False
        ) as temp_wav:

            wav_path = temp_wav.name

        # -----------------------------------------
        # STEP 3: CONVERT ALL FORMATS TO WAV
        # -----------------------------------------

        convert_to_wav(
            input_path,
            wav_path
        )

        # -----------------------------------------
        # STEP 4: TRANSCRIBE USING AZURE SPEECH
        # -----------------------------------------

        transcription = transcribe_audio(wav_path)

        return {
            "filename": original_filename,
            "original_format": extension,
            "converted_format": "wav",
            "sample_rate": 16000,
            "channels": 1,
            "encoding": "PCM signed 16-bit",
            **transcription
        }

    finally:

        # -----------------------------------------
        # STEP 5: CLEAN UP TEMPORARY FILES
        # -----------------------------------------

        for path in (input_path, wav_path):

            if path and os.path.exists(path):

                try:
                    os.remove(path)

                except OSError:
                    app.logger.warning(
                        "Could not delete temporary file: %s",
                        path
                    )

@app.route("/analyze", methods=["POST"])
def analyze():

    data = request.get_json(silent=True)

    if not data or not isinstance(data.get("text"), str):
        return jsonify({
            "success": False,
            "error": "Please provide a text field containing the transcript."
        }), 400

    text = clean_transcript(data["text"])

    if not text:
        return jsonify({
            "success": False,
            "error": "Transcript cannot be empty."
        }), 400

    try:

        # Azure Language analysis
        language_results = analyze_text(text)

        # Meeting decisions and action items
        meeting_results = extract_meeting_details(text)

        return jsonify({

            "success": True,

            "transcript": text,

            "meeting_summary": {

                "sentiment": language_results["sentiment"].get(
                    "sentiment"
                ),

                "confidence_scores": language_results["sentiment"].get(
                    "confidence_scores", {}
                ),

                "key_phrases": language_results["key_phrases"]
            },

            "named_entities": language_results["named_entities"],

            "entity_count": language_results["entity_count"],

            "decisions": meeting_results["decisions"],

            "action_items": meeting_results["action_items"],

            "action_item_count": meeting_results["action_item_count"],
            
            "meetings": meeting_results["meetings"]

        }), 200

    except requests.exceptions.Timeout:

        return jsonify({
            "success": False,
            "error": "Azure Language service timed out."
        }), 504

    except requests.exceptions.HTTPError as error:

        return jsonify({
            "success": False,
            "error": "Azure Language API returned an HTTP error.",
            "details": str(error)
        }), 502

    except requests.exceptions.RequestException as error:

        return jsonify({
            "success": False,
            "error": "Azure Language API request failed.",
            "details": str(error)
        }), 502

    except Exception as error:

        app.logger.exception("Meeting analysis failed.")

        return jsonify({
            "success": False,
            "error": str(error)
        }), 500


@app.route("/history", methods=["GET"])
def history_page():
    return render_template("history.html")

def generate_written_summary(language_results, meeting_results):

    key_phrases = language_results.get("key_phrases", [])

    sentiment_data = language_results.get("sentiment", {})

    sentiment = sentiment_data.get("sentiment", "unknown")

    named_entities = language_results.get("named_entities", {})

    decisions = meeting_results.get("decisions", [])
    action_items = meeting_results.get("action_items", [])

    top_topics = ", ".join(key_phrases[:3])

    if not top_topics:
        top_topics = "No key topics identified"

    # Entity counts

    people = len(named_entities.get("people", []))
    places = len(named_entities.get("places", []))
    organizations = len(named_entities.get("organizations", []))
    dates = len(named_entities.get("dates_and_times", []))
    quantities = len(named_entities.get("quantities", []))

    # Decision summary

    decision_lines = []

    for decision in decisions:
        decision_lines.append(
            "- " + decision.get("description", "")
        )

    decision_summary = "\n".join(decision_lines)

    if not decision_summary:
        decision_summary = "No decisions identified."

    # Action item summary

    action_lines = []

    for item in action_items:

        action_lines.append(
            f"- {item.get('task', 'Unspecified task')} "
            f"(Owner: {item.get('owner', 'Unassigned')}; "
            f"Due: {item.get('due_date', 'Not specified')}; "
            f"Status: {item.get('status', 'pending')})"
        )

    action_summary = "\n".join(action_lines)

    if not action_summary:
        action_summary = "No action items identified."

    # Generate written output

    summary = f"""
MEETING ANALYSIS SUMMARY

Key Phrases:
Identified {len(key_phrases)} key phrases.
Top topics: {top_topics}.

Overall Sentiment:
{sentiment.capitalize()}.

Named Entity Recognition:
People: {people}
Places: {places}
Organizations: {organizations}
Dates and Times: {dates}
Quantities: {quantities}

DECISIONS:
{decision_summary}

ACTION ITEMS:
{action_summary}
"""

    return summary.strip()



@app.route("/process", methods=["POST"])
def process():

    audio_file = request.files.get("file")

    if audio_file is None or not audio_file.filename:
        return jsonify({
            "success": False,
            "error": "Please upload or record an audio file."
        }), 400

    # Generate a unique memo ID.
    memo_id = str(uuid.uuid4())

    created_at = datetime.utcnow().isoformat() + "Z"

    # Preserve the original audio before process_audio_upload
    # consumes the uploaded file.

    audio_file.stream.seek(0)

    original_audio_bytes = audio_file.read()

    audio_file.stream.seek(0)

    original_filename = audio_file.filename

    audio_extension = os.path.splitext(
        original_filename
    )[1].lower()

    original_blob_name = (
        f"original/{memo_id}{audio_extension}"
    )

    audio_format = os.path.splitext(
        audio_file.filename
    )[1].lower().lstrip(".")

    stage_timings = {}

    stt_result = None
    lang_result = None
    meeting_results = None
    tts_result = None

    action_items = []

    error_stage = "speech_to_text"

    with tracer.start_as_current_span(
        "pipeline.process"
    ) as root_span:

        root_span.set_attribute(
            "audio.format",
            audio_format
        )

        try:

            # --------------------------------------
            # STAGE 1: SPEECH TO TEXT
            # --------------------------------------

            error_stage = "speech_to_text"

            with tracer.start_as_current_span(
                "stage.speech_to_text"
            ) as stt_span:

                stt_result, stt_ms = timed_stage(
                    process_audio_upload,
                    audio_file
                )

                # Upload original audio to Azure Blob Storage.

                original_audio_blob = upload_audio_to_blob(
                    original_audio_bytes,
                    original_blob_name,
                    audio_file.mimetype or "application/octet-stream"
                )

                stage_timings["stt_ms"] = stt_ms

                stt_span.set_attribute(
                    "stt.confidence",
                    stt_result["confidence"]
                    if stt_result["confidence"] is not None
                    else -1.0
                )

                stt_span.set_attribute(
                    "stt.word_count",
                    len(stt_result["transcript"].split())
                )

                stt_span.set_attribute(
                    "duration_ms",
                    stt_ms
                )

                stt_span.set_attribute(
                    "stt.audio_duration_seconds",
                    stt_result["duration_seconds"]
                )

            transcript = clean_transcript(
                stt_result["transcript"]
            )

            if not transcript:
                raise ValueError(
                    "No usable transcript was generated."
                )

            # --------------------------------------
            # STAGE 2: LANGUAGE ANALYSIS
            # --------------------------------------

            error_stage = "language_analysis"

            with tracer.start_as_current_span(
                "stage.language_analysis"
            ) as lang_span:

                lang_result, language_ms = timed_stage(
                    analyze_text,
                    transcript
                )

                stage_timings["language_ms"] = language_ms

                lang_span.set_attribute(
                    "entity_count",
                    lang_result["entity_count"]
                )

                lang_span.set_attribute(
                    "keyphrase_count",
                    len(lang_result["key_phrases"])
                )

                lang_span.set_attribute(
                    "sentiment",
                    lang_result["sentiment"].get("sentiment", "unknown")
                )

                lang_span.set_attribute(
                    "duration_ms",
                    language_ms
                )
            # --------------------------------------
            # STAGE 3: MEETING EXTRACTION
            # --------------------------------------

            error_stage = "action_item_extraction"

            with tracer.start_as_current_span(
                "stage.action_item_extraction"
            ) as action_span:

                meeting_results, action_ms = timed_stage(
                    extract_meeting_details,
                    transcript
                )

                stage_timings["action_ms"] = action_ms

                action_items = meeting_results["action_items"]

                action_span.set_attribute(
                    "action_items.count",
                    len(action_items)
                )

                action_span.set_attribute(
                    "decisions.count",
                    len(meeting_results["decisions"])
                )

                action_span.set_attribute(
                    "duration_ms",
                    action_ms
                )

            # --------------------------------------
            # STAGE 4: WRITTEN SUMMARY
            # --------------------------------------

            summary_text = build_meeting_summary(
                lang_result,
                meeting_results
            )

            # --------------------------------------
            # STAGE 5: TEXT TO SPEECH
            # --------------------------------------

            error_stage = "text_to_speech"

            with tracer.start_as_current_span(
                "stage.text_to_speech"
            ) as tts_span:

                tts_result, tts_ms = timed_stage(
                    synthesize,
                    summary_text
                )

                stage_timings["tts_ms"] = tts_ms

                tts_span.set_attribute(
                    "tts.char_count",
                    tts_result["char_count"]
                )

                tts_span.set_attribute(
                    "duration_ms",
                    tts_ms
                )
            # --------------------------------------
            # SAVE GENERATED MP3 AUDIO
            # --------------------------------------

            import base64

            audio_bytes = base64.b64decode(
                tts_result["audio_base64"]
            )

            tts_blob_name = (
                f"summaries/{memo_id}.mp3"
            )

            tts_audio_blob = upload_audio_to_blob(
                audio_bytes,
                tts_blob_name,
                "audio/mpeg"
            )

            # --------------------------------------
            # EMIT APPLICATION INSIGHTS METRICS
            # --------------------------------------

            emit_pipeline_metrics(
                stt_result,
                lang_result,
                meeting_results,
                tts_result,
                stage_timings,
                audio_format
            )

            # --------------------------------------
            # RECORD PIPELINE COMPLETION EVENT
            # --------------------------------------

            emit_pipeline_event(
                stt_result=stt_result,
                lang_result=lang_result,
                meeting_result=meeting_results,
                audio_format=audio_format,
                success=True
            )

            # --------------------------------------
            # SAVE SESSION METRICS
            # --------------------------------------

            log_pipeline_call(
                stt_result,
                lang_result,
                meeting_results,
                stage_timings
            )

            # ============================================================
            # SAVE MEMO HISTORY TO COSMOS DB
            # ============================================================

            memo_record = {

                "id": memo_id,

                "created_at": created_at,

                "filename": original_filename,

                "audio": {

                    "original_blob": original_audio_blob,

                    "summary_blob": tts_audio_blob,

                    "audio_format": "mp3"

                },

                "transcription": {

                    "full_text": transcript,

                    "language": stt_result["language"],

                    "duration_seconds": stt_result["duration_seconds"],

                    "confidence": stt_result["confidence"],

                    "words": stt_result["words"],

                    "segments": stt_result["segments"]

                },

                "summary": {

                    "text": summary_text

                },

                "analysis": {

                    "sentiment": lang_result["sentiment"].get(
                        "sentiment",
                        "Unknown"
                    ),

                    "confidence_scores": lang_result["sentiment"].get(
                        "confidence_scores", {}
                    ),

                    "key_phrases": lang_result["key_phrases"],
            
                    "named_entities": lang_result["named_entities"],

                    "entity_count": lang_result["entity_count"]

                },

                "meeting": {

                    "decisions": meeting_results["decisions"],

                    "action_items": meeting_results["action_items"],

                    "action_item_count": meeting_results["action_item_count"],

                    "meetings": meeting_results["meetings"]

                },

                "domain_metrics": {

                    "action_items_per_meeting": len(
                        meeting_results["action_items"]
                    ),

                    "decisions_per_meeting": len(
                        meeting_results["decisions"]
                    )

                }

            }

            save_memo_to_cosmos(memo_record)

            # --------------------------------------
            # FINAL RESPONSE
            # --------------------------------------

            root_span.set_attribute(
                "pipeline.success",
                True
            )

            return jsonify({

                "success": True,

                "transcription": {
                    "full_text": transcript,
                    "language": stt_result["language"],
                    "duration_seconds": stt_result["duration_seconds"],
                    "confidence": stt_result["confidence"],
                    "words": stt_result["words"],
                    "segments": stt_result["segments"]
                },

                "summary": {
                    "text": summary_text
                },

                "analysis": {
                    "sentiment": lang_result["sentiment"].get(
                        "sentiment",
                        "Unknown"
                    ),

                    "confidence_scores": lang_result[
                        "sentiment"
                    ].get("confidence_scores", {}),

                    "key_phrases": lang_result["key_phrases"],

                    "named_entities": lang_result["named_entities"]
                },

                "meeting": meeting_results,

                "domain_metrics": {
                    "action_items_per_meeting": len(
                        meeting_results["action_items"]
                    ),
                
                    "decisions_per_meeting": len(
                        meeting_results["decisions"]
                    )
                },

                "memo_id": memo_id,

                "created_at": created_at,

                "audio": {

                    "original_blob": original_audio_blob,

                    "summary_blob": tts_audio_blob

                },

                "tts": {
                    "audio_format": "mp3",
                    "char_count": tts_result["char_count"],
                    "audio_size_bytes": len(audio_bytes)
                }
            }), 200

        except UnsupportedAudioFormat as error:
            return jsonify({
                "success": False,
                "error": str(error)
            }), 415

        except Exception as error:

            app.logger.exception(
                "Meeting processing failed at stage: %s",
                error_stage
            )

            emit_pipeline_event(
                stt_result=stt_result,
                lang_result=lang_result,
                meeting_result=meeting_results,
                audio_format=audio_format,
                success=False,
                error_stage=error_stage,
                error_msg=str(error)
            )

            root_span.set_attribute(
                "pipeline.success",
                False
            )

            root_span.set_attribute(
                "pipeline.error_stage",
                error_stage
            )

            return jsonify({
                "success": False,
                "error": str(error),
                "error_stage": error_stage
            }), 500

# ============================================================
# MEMO HISTORY API
# ============================================================
@app.route("/memo-history/<memo_id>/audio", methods=["GET"])
def get_summary_audio(memo_id):
    try:
        memo = get_memo_by_id(memo_id)

        if not memo:
            return jsonify({
                "success": False,
                "error": "Memo not found."
            }), 404

        # This matches the field used when saving memo_record.
        audio_blob_name = memo.get("audio", {}).get("summary_blob")

        if not audio_blob_name:
            return jsonify({
                "success": False,
                "error": "No summary audio is saved for this meeting."
            }), 404

        if storage.container_client is None:
            raise RuntimeError("Azure Blob Storage is not initialized.")

        blob_client = storage.container_client.get_blob_client(
            audio_blob_name
        )
        audio_data = blob_client.download_blob().readall()

        return send_file(
            BytesIO(audio_data),
            mimetype="audio/mpeg",
            as_attachment=False,
            download_name="meeting_summary.mp3"
        )

    except Exception:
        app.logger.exception(
            "Could not retrieve summary audio for memo %s.",
            memo_id
        )

        return jsonify({
            "success": False,
            "error": "Could not retrieve summary audio."
        }), 500

@app.route("/memo-history", methods=["GET"])
def memo_history():

    try:

        limit = request.args.get(
            "limit",
            default=20,
            type=int
        )

        limit = max(1, min(limit, 100))

        memos = get_memo_history(limit)

        return jsonify({

            "success": True,

            "total": len(memos),

            "memos": memos

        }), 200

    except Exception:

        app.logger.exception(
            "Could not retrieve memo history."
        )

        return jsonify({

            "success": False,

            "error": "Could not retrieve memo history."

        }), 500

@app.route("/memo-history/<memo_id>", methods=["GET"])
def memo_history_detail(memo_id):
    try:
        memo = get_memo_by_id(memo_id)

        if not memo:
            return jsonify({
                "success": False,
                "error": "Memo not found."
            }), 404

        return jsonify({
            "success": True,
            "memo": memo
        }), 200

    except Exception:
        app.logger.exception("Could not retrieve memo.")

        return jsonify({
            "success": False,
            "error": "Could not retrieve memo."
        }), 500

# ============================================================
# TRANSCRIPT CLEANUP
# ============================================================

def clean_transcript(text):
    """
    Clean unnecessary whitespace and formatting
    from the generated transcript.
    """

    if not text:
        return ""

    text = re.sub(
        r"[ \t]+",
        " ",
        text
    )

    text = re.sub(
        r"\n{3,}",
        "\n\n",
        text
    )

    return text.strip()


# ============================================================
# FLASK API ROUTES
# ============================================================

@app.route("/", methods=["GET"])
def home():
    return render_template("index.html")

@app.route("/health", methods=["GET"])
def health():

    return jsonify({

        "status": "healthy",

        "speech_configured": bool(
            AZURE_SPEECH_KEY and AZURE_SPEECH_REGION
        ),

        "language_configured": bool(
            AZURE_LANGUAGE_KEY and AZURE_LANGUAGE_ENDPOINT
        ),

        "cosmos_configured": bool(
            AZURE_COSMOS_ENDPOINT
            and AZURE_COSMOS_KEY
            and cosmos_container is not None
        ),

        "cosmos_configured": bool(
            AZURE_COSMOS_ENDPOINT
            and AZURE_COSMOS_KEY
            and cosmos_container is not None
        )

    })

# ============================================================
# AUDIO UPLOAD AND PROCESSING
# ============================================================

@app.route("/transcribe", methods=["POST"])
def transcribe():

    try:

        uploaded_file = request.files.get("file")

        transcription = process_audio_upload(uploaded_file)

        return jsonify({
            "success": True,
            "filename": transcription["filename"],
            "transcript": transcription["transcript"],
            "language": transcription["language"],
            "duration_seconds": transcription["duration_seconds"],
            "confidence": transcription["confidence"],
            "words": transcription["words"]
        }), 200

    except UnsupportedAudioFormat as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 415

    except ValueError as error:

        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    except TimeoutError as error:

        return jsonify({
            "success": False,
            "error": str(error)
        }), 504

    except Exception as error:

        app.logger.exception("Transcription failed.")

        return jsonify({
            "success": False,
            "error": "Audio transcription failed.",
            "details": str(error)
        }), 500

# ============================================================
# TELEMETRY SUMMARY ENDPOINT
# ============================================================

@app.route("/telemetry-summary", methods=["GET"])
def telemetry_summary():

    with session_log_lock:
        calls = list(session_log)

    if not calls:
        return jsonify({
            "message": "No calls yet",
            "total_meetings": 0
        })

    # --------------------------------------
    # CONFIDENCE STATISTICS
    # --------------------------------------

    confidences = [
        e["confidence"]
        for e in calls
        if e["confidence"] is not None
    ]

    avg_confidence = (
        round(statistics.mean(confidences), 3)
        if confidences else None
    )

    min_confidence = (
        round(min(confidences), 3)
        if confidences else None
    )

    # --------------------------------------
    # MEETING DOMAIN METRICS
    # --------------------------------------

    action_counts = [
        e["action_items"] for e in calls
    ]

    decision_counts = [
        e["decisions"] for e in calls
    ]

    total_action_items = sum(action_counts)
    total_decisions = sum(decision_counts)

    avg_action_items = round(
        statistics.mean(action_counts), 2
    )

    avg_decisions = round(
        statistics.mean(decision_counts), 2
    )

    # --------------------------------------
    # STT LATENCY P95
    # --------------------------------------

    stt_latencies = sorted(
        e["stt_ms"] for e in calls
    )

    p95_index = max(
        0,
        int(len(stt_latencies) * 0.95 + 0.999999) - 1
    )

    p95_stt_ms = round(
        stt_latencies[p95_index], 2
    )

    # --------------------------------------
    # SENTIMENT BREAKDOWN
    # --------------------------------------

    sentiment_breakdown = {
        sentiment: sum(
            1 for e in calls
            if e["sentiment"] == sentiment
        )
        for sentiment in [
            "positive",
            "neutral",
            "negative"
        ]
    }

    # --------------------------------------
    # FINAL RESPONSE
    # --------------------------------------

    return jsonify({

        "product": "Meeting Minutes Bot",

        "total_meetings": len(calls),

        "avg_confidence": avg_confidence,

        "min_confidence": min_confidence,

        "p95_stt_ms": p95_stt_ms,

        # DOMAIN METRICS
        "total_action_items": total_action_items,

        "avg_action_items_per_meeting": avg_action_items,

        "total_decisions": total_decisions,

        "avg_decisions_per_meeting": avg_decisions,

        # OTHER METRICS
        "sentiment_breakdown": sentiment_breakdown,

        "meetings": calls[-10:]

    })
# ============================================================
# ERROR HANDLERS
# ============================================================

@app.errorhandler(413)
def file_too_large(error):

    return jsonify({
        "success": False,
        "error": "File is too large. Maximum upload size is 25 MB."
    }), 413


@app.errorhandler(404)
def not_found(error):

    return jsonify({
        "success": False,
        "error": "The requested endpoint does not exist."
    }), 404


@app.errorhandler(405)
def method_not_allowed(error):

    return jsonify({
        "success": False,
        "error": "This HTTP method is not allowed for this endpoint."
    }), 405

@app.route("/ui")
def frontend():
    return render_template("index.html")

# ============================================================
# APPLICATION STARTUP
# ============================================================
# Initialize Cosmos DB whenever the Flask application loads.
# This also runs when Gunicorn imports app.py.

initialize_azure_storage()


if __name__ == "__main__":

    port = int(os.environ.get("PORT", 5000))

    app.run(
        host="0.0.0.0",
        port=port,
        debug=os.environ.get(
            "FLASK_DEBUG", "false"
        ).lower() == "true"
    )
