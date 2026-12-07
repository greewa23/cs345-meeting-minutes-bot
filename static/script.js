
// ============================================================
// MEETING MINUTES BOT - MAIN SCRIPT
// Handles recording, uploading, analysis, results, and downloads
// ============================================================

let mediaRecorder = null;
let recordedChunks = [];
let recordedBlob = null;

// ------------------------------------------------------------
// INITIALIZE EVENT LISTENERS
// ------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {

    document.getElementById("recordBtn")
        ?.addEventListener("click", startRecording);

    document.getElementById("stopBtn")
        ?.addEventListener("click", stopRecording);

    document.getElementById("submitBtn")
        ?.addEventListener("click", submitAudio);

    document.getElementById("downloadMarkdown")
        ?.addEventListener("click", downloadMarkdown);

    document.getElementById("downloadICS")
        ?.addEventListener("click", downloadICS);

    document.getElementById("audioFile")
        ?.addEventListener("change", () => {

            recordedBlob = null;

            const recordedAudio =
                document.getElementById("recordedAudio");

            if (recordedAudio) {
                recordedAudio.hidden = true;
                recordedAudio.src = "";
            }
        });
});


// ------------------------------------------------------------
// START RECORDING
// ------------------------------------------------------------

async function startRecording() {

    try {

        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            throw new Error("Audio recording is not supported by this browser.");
        }

        const stream = await navigator.mediaDevices.getUserMedia({
            audio: true
        });

        recordedChunks = [];
        recordedBlob = null;

        const options = {};

        if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) {
            options.mimeType = "audio/webm;codecs=opus";
        }

        mediaRecorder = new MediaRecorder(stream, options);

        mediaRecorder.ondataavailable = event => {
            if (event.data.size > 0) {
                recordedChunks.push(event.data);
            }
        };

        mediaRecorder.onstop = () => {

            recordedBlob = new Blob(recordedChunks, {
                type: mediaRecorder.mimeType || "audio/webm"
            });

            const audioURL = URL.createObjectURL(recordedBlob);

            const audioPlayer = document.getElementById("recordedAudio");

            audioPlayer.src = audioURL;
            audioPlayer.hidden = false;

            document.getElementById("recordStatus").textContent =
                "Recording saved. Ready to submit.";

            // Stop microphone access.
            stream.getTracks().forEach(track => track.stop());
        };

        mediaRecorder.start();

        document.getElementById("recordBtn").disabled = true;
        document.getElementById("stopBtn").disabled = false;

        document.getElementById("recordStatus").textContent =
            "Recording in progress...";

    } catch (error) {

        console.error("Recording error:", error);

        document.getElementById("recordStatus").textContent =
            "Recording error: " + error.message;
    }
}


// ------------------------------------------------------------
// STOP RECORDING
// ------------------------------------------------------------

function stopRecording() {

    if (mediaRecorder && mediaRecorder.state !== "inactive") {
        mediaRecorder.stop();
    }

    document.getElementById("recordBtn").disabled = false;
    document.getElementById("stopBtn").disabled = true;
}


// ------------------------------------------------------------
// SUBMIT AUDIO FOR ANALYSIS
// ------------------------------------------------------------

async function submitAudio() {

    const submitButton = document.getElementById("submitBtn");
    const statusMessage = document.getElementById("statusMessage");

    const audioFileInput = document.getElementById("audioFile");

    let audioFile = null;

    // Prefer a newly selected uploaded file.
    if (audioFileInput.files.length > 0) {

        audioFile = audioFileInput.files[0];

    } else if (recordedBlob) {

        // Otherwise, use the recorded audio.
        audioFile = new File(
            [recordedBlob],
            "recording.webm",
            { type: recordedBlob.type }
        );
    }

    if (!audioFile) {

        statusMessage.textContent =
            "Please upload an audio file or record a meeting first.";

        return;
    }

    // Check file size (25 MB maximum).
    const maxSize = 25 * 1024 * 1024;

    if (audioFile.size > maxSize) {

        statusMessage.textContent =
            "File is too large. Maximum size is 25 MB.";

        return;
    }

    // Check supported formats.
    const allowedTypes = [
        "audio/wav",
        "audio/x-wav",
        "audio/mpeg",
        "audio/mp3",
        "audio/webm",
        "audio/webm;codecs=opus"
    ];

    const allowedExtensions = ["wav", "mp3", "webm"];

    const extension = audioFile.name.split(".").pop().toLowerCase();


    if (
        !allowedTypes.includes(audioFile.type) &&
        !allowedExtensions.includes(extension)
    ) {

        statusMessage.textContent =
            "Please upload a WAV or MP3 file.";

        return;
    }

    const formData = new FormData();

    // IMPORTANT: Flask expects the field name "file".
    formData.append("file", audioFile);

    submitButton.disabled = true;
    statusMessage.textContent =
        "Uploading audio and analyzing meeting. Please wait...";

    try {

        const response = await fetch("/process", {
            method: "POST",
            body: formData
        });

        const data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(
                data.error || "Meeting analysis failed."
            );
        }

        displayResults(data);

        statusMessage.textContent =
            "Meeting analysis completed successfully!";

        document.getElementById("results").hidden = false;

        document.getElementById("results").scrollIntoView({
            behavior: "smooth"
        });

    } catch (error) {

        console.error("Analysis error:", error);

        statusMessage.textContent =
            "Error: " + error.message;

    } finally {

        submitButton.disabled = false;
    }
}


// ------------------------------------------------------------
// DISPLAY ANALYSIS RESULTS
// ------------------------------------------------------------

function displayResults(data) {

    const transcription = data.transcription || {};
    const summary = data.summary || {};
    const analysis = data.analysis || {};
    const meeting = data.meeting || {};

    // Summary.
    document.getElementById("summary").textContent =
        summary.text || "No summary available.";

    // Transcript.
    document.getElementById("transcript").textContent =
        transcription.full_text || "No transcript available.";

    // Key phrases.
    const keyPhraseContainer = document.getElementById("keyPhrases");

    keyPhraseContainer.replaceChildren();

    (analysis.key_phrases || []).forEach(phrase => {

        const tag = document.createElement("span");

        tag.className = "tag";
        tag.textContent =
            typeof phrase === "string"
                ? phrase
                : phrase.text || JSON.stringify(phrase);

        keyPhraseContainer.appendChild(tag);
    });

    // Sentiment.
    document.getElementById("sentiment").textContent =
        analysis.sentiment || "Unavailable";

    const scores = analysis.confidence_scores || {};

    document.getElementById("sentimentScores").textContent =
        Object.entries(scores)
            .map(([key, value]) => `${key}: ${value}`)
            .join(" | ");

    // Named entities.
    displayAnalysisEntities(analysis.named_entities || {});

    // Decisions.
    displayAnalysisList(
        "decisions",
        meeting.decisions || [],
        item => item.description || item
    );

    // Action items.
    displayActionItems(meeting.action_items || []);

    // Scheduled meetings.
    displayMeetings(meeting.meetings || []);

    // Save memo ID for reference.
    // --------------------------------------------------------
    // SAVE CONFIRMATION AND MEMO HISTORY LINK
    // --------------------------------------------------------

    const saveStatus = document.getElementById("saveStatus");

    if (data.memo_id) {

        saveStatus.replaceChildren();

        const message = document.createElement("span");
        message.textContent = "Meeting saved successfully! ";

        const historyLink = document.createElement("a");
        historyLink.href = "/history";
        historyLink.textContent = "View Memo History";

        saveStatus.appendChild(message);
        saveStatus.appendChild(historyLink);

    } else {

        saveStatus.textContent =
            "Meeting analysis completed, but no memo ID was returned.";
    }


    // --------------------------------------------------------
    // TEXT-TO-SPEECH AUDIO
    // --------------------------------------------------------

    const ttsAudio = document.getElementById("ttsAudio");
    const ttsMessage = document.getElementById("ttsMessage");

    if (ttsAudio && data.memo_id && data.audio?.summary_blob) {

        ttsAudio.src =
            `/memo-history/${encodeURIComponent(data.memo_id)}/audio`;

        ttsAudio.hidden = false;

        if (ttsMessage) {
            ttsMessage.textContent =
                "Listen to your generated meeting summary:";
        }

    } else {

        if (ttsAudio) {
            ttsAudio.removeAttribute("src");
            ttsAudio.hidden = true;
        }

        if (ttsMessage) {
            ttsMessage.textContent =
                "No summary audio is available.";
        }
    }
    }

// ------------------------------------------------------------
// DISPLAY NAMED ENTITIES
// ------------------------------------------------------------

function displayAnalysisEntities(entities) {

    const tbody = document.getElementById("entities");

    tbody.replaceChildren();

    Object.entries(entities).forEach(([category, items]) => {

        (items || []).forEach(entity => {

            const row = document.createElement("tr");

            const nameCell = document.createElement("td");
            nameCell.textContent = entity.text || "";

            const categoryCell = document.createElement("td");
            categoryCell.textContent =
                entity.category || category;

            const confidenceCell = document.createElement("td");

            const confidence = entity.confidence_score;

            confidenceCell.textContent =
                typeof confidence === "number"
                    ? `${(confidence * 100).toFixed(1)}%`
                    : "Unavailable";

            row.appendChild(nameCell);
            row.appendChild(categoryCell);
            row.appendChild(confidenceCell);

            tbody.appendChild(row);
        });
    });

    if (!tbody.children.length) {

        const row = document.createElement("tr");
        const cell = document.createElement("td");

        cell.colSpan = 3;
        cell.textContent = "No named entities found.";

        row.appendChild(cell);
        tbody.appendChild(row);
    }
}

// ------------------------------------------------------------
// DISPLAY DECISIONS
// ------------------------------------------------------------

function displayAnalysisList(elementId, items, formatter) {

    const list = document.getElementById(elementId);

    list.replaceChildren();

    if (!items.length) {

        const item = document.createElement("li");
        item.textContent = "None found.";

        list.appendChild(item);
        return;
    }

    items.forEach(entry => {

        const item = document.createElement("li");

        item.textContent = formatter(entry);

        list.appendChild(item);
    });
}


// ------------------------------------------------------------
// DISPLAY ACTION ITEMS
// ------------------------------------------------------------

function displayActionItems(items) {

    const tbody = document.getElementById("actionItems");

    tbody.replaceChildren();

    if (!items.length) {

        const row = document.createElement("tr");
        const cell = document.createElement("td");

        cell.colSpan = 4;
        cell.textContent = "No action items found.";

        row.appendChild(cell);
        tbody.appendChild(row);

        return;
    }

    items.forEach(action => {

        const row = document.createElement("tr");

        const values = [
            action.task,
            action.owner,
            action.due_date,
            action.status
        ];

        values.forEach(value => {

            const cell = document.createElement("td");

            cell.textContent = value || "Not specified";

            row.appendChild(cell);
        });

        tbody.appendChild(row);
    });
}


// ------------------------------------------------------------
// DISPLAY SCHEDULED MEETINGS
// ------------------------------------------------------------

function displayMeetings(meetings) {

    const container = document.getElementById("meetings");

    container.replaceChildren();

    if (!meetings.length) {

        container.textContent = "No scheduled meetings found.";
        return;
    }

    meetings.forEach(meeting => {

        const card = document.createElement("div");
        card.className = "meeting-item";

        const title = document.createElement("h4");
        title.textContent = meeting.title || "Untitled Meeting";

        const date = document.createElement("p");
        date.textContent =
            `Date: ${meeting.date || "Not specified"}`;

        const time = document.createElement("p");
        time.textContent =
            `Time: ${meeting.time || "Not specified"}`;

        const description = document.createElement("p");
        description.textContent =
            meeting.description || "No description available.";

        card.appendChild(title);
        card.appendChild(date);
        card.appendChild(time);
        card.appendChild(description);

        container.appendChild(card);
    });
}


// ------------------------------------------------------------
// DOWNLOAD MARKDOWN MEETING MINUTES
// ------------------------------------------------------------

function downloadMarkdown() {

    const summary = document.getElementById("summary").textContent;
    const transcript = document.getElementById("transcript").textContent;

    const decisions = getListText("decisions");

    const actionRows = [
        ...document.querySelectorAll("#actionItems tr")
    ];

    const meetingCards = [
        ...document.querySelectorAll("#meetings .meeting-item")
    ];

    let markdown = `# Meeting Minutes

## Summary

${summary}

## Full Transcript

${transcript}

## Decisions

${decisions}

## Action Items

`;

    actionRows.forEach(row => {

        const cells = [...row.querySelectorAll("td")];

        if (cells.length === 4) {
            markdown += `- **Task:** ${cells[0].textContent}
  - **Owner:** ${cells[1].textContent}
  - **Due date:** ${cells[2].textContent}
  - **Status:** ${cells[3].textContent}\n`;
        }
    });

    markdown += "\n## Scheduled Meetings\n\n";

    meetingCards.forEach(card => {
        markdown += `### ${card.querySelector("h4").textContent}\n`;

        card.querySelectorAll("p").forEach(p => {
            markdown += `- ${p.textContent}\n`;
        });

        markdown += "\n";
    });

    downloadFile(
        markdown,
        "meeting-minutes.md",
        "text/markdown"
    );
}


// ------------------------------------------------------------
// DOWNLOAD CALENDAR FILE (.ICS)
// ------------------------------------------------------------


async function downloadICS() {

    const decisions = getListText("decisions")
        .split("\n")
        .filter(Boolean)
        .map(item => ({
            description: item.replace(/^- /, "")
        }));

    const actionRows = [
        ...document.querySelectorAll("#actionItems tr")
    ];

    const action_items = [];

    actionRows.forEach(row => {

        const cells = [...row.querySelectorAll("td")];

        if (cells.length !== 4) return;

        if (
            !cells[0].textContent ||
            cells[0].textContent === "No action items found."
        ) return;

        action_items.push({
            task: cells[0].textContent.trim(),
            owner: cells[1].textContent.trim(),
            due_date: cells[2].textContent.trim(),
            status: cells[3].textContent.trim()
        });
    });

    const meetingCards = [
        ...document.querySelectorAll("#meetings .meeting-item")
    ];

    const meetings = [];

    meetingCards.forEach(card => {

        const title =
            card.querySelector("h4")?.textContent || "Meeting";

        const paragraphs = [...card.querySelectorAll("p")];

        const date = paragraphs[0]?.textContent
            .replace("Date:", "")
            .trim();

        const time = paragraphs[1]?.textContent
            .replace("Time:", "")
            .trim();

        const description =
            paragraphs[2]?.textContent || "";

        if (!date || date === "Not specified") return;

        meetings.push({
            title: title,
            date: date,
            time: !time || time === "Not specified"
                ? null
                : time,
            description: description
        });
    });

    try {

        const response = await fetch("/export/ics", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                decisions: decisions,
                action_items: action_items,
                meetings: meetings
            })
        });

        if (!response.ok) {

            const error = await response.json();

            throw new Error(
                error.error || "Calendar export failed."
            );
        }

        const blob = await response.blob();

        const url = URL.createObjectURL(blob);

        const link = document.createElement("a");

        link.href = url;
        link.download = "meeting_minutes.ics";

        document.body.appendChild(link);

        link.click();

        link.remove();

        URL.revokeObjectURL(url);

    } catch (error) {

        console.error("Calendar export error:", error);

        alert("Could not export calendar: " + error.message);
    }
}

// ------------------------------------------------------------
// HELPER FUNCTIONS
// ------------------------------------------------------------

function getListText(elementId) {

    const items = document.querySelectorAll(
        `#${elementId} li`
    );

    return [...items]
        .map(item => `- ${item.textContent}`)
        .join("\n");
}


function formatICSDate(date) {

    return date.toISOString()
        .replace(/[-:]/g, "")
        .replace(/\.\d{3}/, "");
}


function escapeICS(value) {

    return String(value)
        .replace(/\\/g, "\\\\")
        .replace(/\n/g, "\\n")
        .replace(/,/g, "\\,")
        .replace(/;/g, "\\;");
}


function downloadFile(content, filename, mimeType) {

    const blob = new Blob([content], {
        type: `${mimeType};charset=utf-8`
    });

    const url = URL.createObjectURL(blob);

    const link = document.createElement("a");

    link.href = url;
    link.download = filename;

    document.body.appendChild(link);

    link.click();

    link.remove();

    URL.revokeObjectURL(url);
}
