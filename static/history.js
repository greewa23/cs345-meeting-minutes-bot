
document.addEventListener("DOMContentLoaded", loadMemoHistory);


// ------------------------------------------------------------
// LOAD MEMO HISTORY
// ------------------------------------------------------------


async function loadMemoHistory() {

    const memoList = document.getElementById("memoList");
    const historyStatus = document.getElementById("historyStatus");

    if (!memoList || !historyStatus) {
        console.error("History page is missing memoList or historyStatus.");
        return;
    }

    historyStatus.textContent = "Loading saved meetings...";

    try {

        const response = await fetch("/memo-history");

        if (!response.ok) {
            throw new Error(`Server returned HTTP ${response.status}`);
        }

        const data = await response.json();

        console.log("Memo history response:", data);

        // Accept the response structure returned by Flask.
        const memos = data.memos || [];

        if (!Array.isArray(memos)) {
            throw new Error("Memo history response does not contain a valid memos array.");
        }

        memoList.replaceChildren();

        if (memos.length === 0) {
            historyStatus.textContent = "No saved meetings found.";
            return;
        }

        historyStatus.textContent =
            `Found ${memos.length} saved meeting(s).`;

        memos.forEach(memo => {

            const button = document.createElement("button");

            button.type = "button";
            button.className = "memo-button";

            button.textContent =
                `${memo.filename || "Untitled Meeting"} - ${
                    memo.created_at
                        ? new Date(memo.created_at).toLocaleString()
                        : "Date unavailable"
                }`;

            button.addEventListener("click", () => {
                loadMemoDetails(memo.id);
            });

            const card = document.createElement("div");
            card.className = "memo-card";
            card.appendChild(button);

            memoList.appendChild(card);
        });

    } catch (error) {

        console.error("Memo history error:", error);

        historyStatus.textContent =
            "Error loading memo history: " + error.message;
    }
}


// ------------------------------------------------------------
// LOAD INDIVIDUAL MEMO DETAILS
// ------------------------------------------------------------

async function loadMemoDetails(memoId) {

    try {

        const response = await fetch(
            `/memo-history/${encodeURIComponent(memoId)}`
        );

        const data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.error || "Could not load memo.");
        }

        const memo = data.memo;

        document.getElementById("memoDetails").hidden = false;

        document.getElementById("detailTitle").textContent =
            memo.filename || "Untitled Meeting";

        document.getElementById("detailDate").textContent =
            memo.created_at
                ? new Date(memo.created_at).toLocaleString()
                : "Date unavailable";

        document.getElementById("detailSummary").textContent =
            memo.summary?.text || "No summary available.";

        document.getElementById("detailTranscript").textContent =
            memo.transcription?.full_text || "No transcript available.";

        document.getElementById("detailSentiment").textContent =
            memo.analysis?.sentiment || "Unavailable";


        // Display saved text-to-speech audio.
        displayMemoAudio(memo);


        // Key phrases.
        displayList(
            "detailPhrases",
            (memo.analysis?.key_phrases || []).map(item =>
                typeof item === "string"
                    ? item
                    : item.text || JSON.stringify(item)
            )
        );


        // Named entities.
        displayEntities(memo.analysis?.named_entities || {});


        // Decisions.
        displayList(
            "detailDecisions",
            (memo.meeting?.decisions || []).map(item =>
                typeof item === "string"
                    ? item
                    : item.description || "Decision"
            )
        );


        // Action items.
        displayList(
            "detailActions",
            (memo.meeting?.action_items || []).map(item =>
                `${item.task || "Task not specified"} | Owner: ${
                    item.owner || "Not specified"
                } | Due: ${
                    item.due_date || "Not specified"
                } | Status: ${
                    item.status || "Not specified"
                }`
            )
        );


        // Scheduled meetings.
        displayList(
            "detailMeetings",
            (memo.meeting?.meetings || []).map(item =>
                `${item.title || "Untitled Meeting"} | ${
                    item.date || "Date not specified"
                } ${item.time || ""} | ${
                    item.description || ""
                }`
            )
        );


        document.getElementById("memoDetails").scrollIntoView({
            behavior: "smooth"
        });

    } catch (error) {

        console.error("Memo detail error:", error);

        alert("Could not load memo: " + error.message);
    }
}


// ------------------------------------------------------------
// DISPLAY SAVED TEXT-TO-SPEECH AUDIO
// ------------------------------------------------------------

function displayMemoAudio(memo) {

    const audioPlayer = document.getElementById("detailAudio");
    const audioMessage = document.getElementById("detailAudioMessage");

    if (!audioPlayer || !audioMessage) {
        console.error("Memo history audio elements are missing.");
        return;
    }

    // Clear any previously selected meeting's audio.
    audioPlayer.pause();
    audioPlayer.removeAttribute("src");
    audioPlayer.hidden = true;
    audioPlayer.load();

    // The audio reference is saved in the memo's audio object.
    const audioBlob = memo.audio?.summary_blob;

    if (!audioBlob) {

        audioMessage.textContent =
            "No saved text-to-speech audio is available for this meeting.";

        return;
    }

    // Ask Flask to retrieve and stream the saved Blob Storage audio.
    audioPlayer.src =
        `/memo-history/${encodeURIComponent(memo.id)}/audio`;

    audioPlayer.hidden = false;

    audioMessage.textContent =
        "Your saved meeting summary audio is ready. Press play to listen.";

    audioPlayer.onerror = () => {

        audioMessage.textContent =
            "The saved audio could not be played. Check the audio file in Blob Storage.";

        audioPlayer.hidden = true;
    };
}


// ------------------------------------------------------------
// DISPLAY LISTS
// ------------------------------------------------------------

function displayList(elementId, items) {

    const list = document.getElementById(elementId);

    if (!list) return;

    list.replaceChildren();

    if (!items.length) {

        const li = document.createElement("li");
        li.textContent = "None found.";

        list.appendChild(li);
        return;
    }

    items.forEach(item => {

        const li = document.createElement("li");
        li.textContent = item ?? "";

        list.appendChild(li);
    });
}


// ------------------------------------------------------------
// DISPLAY NAMED ENTITIES
// ------------------------------------------------------------

function displayEntities(entities) {

    const container = document.getElementById("detailEntities");

    if (!container) return;

    container.replaceChildren();

    const entries = Object.entries(entities);

    if (!entries.length) {
        container.textContent = "No named entities found.";
        return;
    }

    entries.forEach(([category, items]) => {

        const heading = document.createElement("h4");

        heading.textContent = category.replaceAll("_", " ");

        container.appendChild(heading);

        const list = document.createElement("ul");

        (items || []).forEach(entity => {

            const li = document.createElement("li");

            li.textContent =
                `${entity.text || ""} (${entity.category || category})`;

            list.appendChild(li);
        });

        if (!items || items.length === 0) {

            const li = document.createElement("li");

            li.textContent = "None found.";

            list.appendChild(li);
        }

        container.appendChild(list);
    });
}
