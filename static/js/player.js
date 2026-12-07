/* EmpathTune Coordinated Audio Controller, User-Managed Queue & Listening Tracker */
(function () {
    "use strict";

    var ACTIVE_USER_STORAGE_KEY = "empath_active_user_id";
    var STATE_STORAGE_PREFIX = "empath_player_state_v1:";
    var QUEUE_STORAGE_PREFIX = "empath_player_queue_v1:";
    var LEGACY_STORAGE_KEYS = [
        "empathtune_player_state_v2",
        "empathtune_player_state_v1",
        "empath_player_state_v1",
        "empath_player_queue_v1",
    ];
    var ITUNES_ATTRIBUTION = "Preview provided by Apple Music / iTunes";
    var SILENT_UNLOCK_WAV =
        "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
    var MAX_QUEUE_ITEMS = 50;
    var MAX_HISTORY_ITEMS = 25;
    var AUTO_REFILL_THRESHOLD = 3;
    var AUTO_REFILL_BATCH_LIMIT = 12;
    var REFILL_ERROR_COOLDOWN_MS = 5000;
    var CHECKIN_LISTEN_THRESHOLD_SEC = 10;
    var CHECKIN_GLOBAL_COOLDOWN_MS = 2 * 60 * 1000;
    var CHECKIN_TRACK_SNOOZE_MS = 10 * 60 * 1000;

    var audio = document.getElementById("empath-audio");
    var playerBar = document.getElementById("empath-player-bar");
    if (!audio || !playerBar) {
        return;
    }

    var eventsUrl = playerBar.getAttribute("data-events-url") || "/music/api/listening-events/";
    var queueRefillUrl = playerBar.getAttribute("data-queue-refill-url") || "/music/api/queue/refill/";
    var checkinStatusTemplate =
        playerBar.getAttribute("data-checkin-status-template") || "/music/api/tracks/0/check-in-status/";
    var quickFeelingTemplate =
        playerBar.getAttribute("data-quick-feeling-template") || "/music/api/tracks/0/quick-feeling/";
    var barCsrfToken = playerBar.getAttribute("data-csrf-token") || "";

    function resolveActiveUserId() {
        var rawId = "";
        if (document.body) {
            if (document.body.dataset && document.body.dataset.userId) {
                rawId = String(document.body.dataset.userId).trim();
            } else if (typeof document.body.getAttribute === "function") {
                rawId = String(document.body.getAttribute("data-user-id") || "").trim();
            }
        }
        if (!rawId && playerBar && typeof playerBar.getAttribute === "function") {
            rawId = String(playerBar.getAttribute("data-user-id") || "").trim();
        }
        return rawId || "anon";
    }

    var activeUserId = resolveActiveUserId();
    var STORAGE_KEY = STATE_STORAGE_PREFIX + activeUserId;
    var QUEUE_STORAGE_KEY = QUEUE_STORAGE_PREFIX + activeUserId;
    var isLoggingOut = false;
    var isResettingState = false;

    function safeGetStorageItem(key) {
        try {
            if (window.sessionStorage && typeof window.sessionStorage.getItem === "function") {
                return window.sessionStorage.getItem(key);
            }
        } catch (_err) {
            /* sessionStorage unavailable */
        }
        return null;
    }

    function safeSetStorageItem(key, value) {
        try {
            if (window.sessionStorage && typeof window.sessionStorage.setItem === "function") {
                window.sessionStorage.setItem(key, String(value));
            }
        } catch (_err) {
            /* sessionStorage unavailable or quota exceeded */
        }
    }

    function safeRemoveStorageItem(key) {
        try {
            if (!window.sessionStorage) {
                return;
            }
            if (typeof window.sessionStorage.removeItem === "function") {
                window.sessionStorage.removeItem(key);
            } else {
                delete window.sessionStorage[key];
            }
        } catch (_err) {
            /* sessionStorage unavailable */
        }
    }

    function purgePlayerSessionStorage() {
        try {
            var store = window.sessionStorage;
            if (!store) {
                return;
            }
            var keysToRemove = LEGACY_STORAGE_KEYS.concat([STORAGE_KEY, QUEUE_STORAGE_KEY]);
            if (typeof store.length === "number" && typeof store.key === "function") {
                for (var idx = 0; idx < store.length; idx += 1) {
                    var k = store.key(idx);
                    if (
                        k &&
                        (k.indexOf("empath_player_") === 0 || k.indexOf("empathtune_player_") === 0)
                    ) {
                        keysToRemove.push(k);
                    }
                }
            }
            var propKeys = Object.keys(store);
            for (var pIdx = 0; pIdx < propKeys.length; pIdx += 1) {
                var pk = propKeys[pIdx];
                if (
                    pk &&
                    (pk.indexOf("empath_player_") === 0 || pk.indexOf("empathtune_player_") === 0)
                ) {
                    keysToRemove.push(pk);
                }
            }
            for (var rIdx = 0; rIdx < keysToRemove.length; rIdx += 1) {
                safeRemoveStorageItem(keysToRemove[rIdx]);
            }
        } catch (_err) {
            /* Ignore storage iteration restrictions */
        }
    }

    var titleEl = document.getElementById("empath-track-title");
    var artistEl = document.getElementById("empath-track-artist");
    var artworkWrapEl = document.getElementById("empath-artwork-wrap");
    var attributionRowEl = document.getElementById("empath-attribution-row");
    var attributionTextEl = document.getElementById("empath-attribution-text");
    var storeLinkEl = document.getElementById("empath-store-link");

    var prevBtn = document.getElementById("empath-prev-btn");
    var playBtn = document.getElementById("empath-play-btn");
    var nextBtn = document.getElementById("empath-next-btn");
    var replayBtn = document.getElementById("empath-replay-btn");
    var statusEl = document.getElementById("empath-player-status");
    var currentTimeEl = document.getElementById("empath-current-time");
    var durationEl = document.getElementById("empath-duration");
    var seekEl = document.getElementById("empath-seek");

    var queueToggleBtn = document.getElementById("empath-queue-toggle-btn");
    var queueCountEl = document.getElementById("empath-queue-count");
    var queuePanelEl = document.getElementById("empath-queue-panel");
    var queueListEl = document.getElementById("empath-queue-list");
    var queueSummaryEl = document.getElementById("empath-queue-summary");
    var queueRefillStatusEl = document.getElementById("empath-queue-refill-status");
    var queueClearBtn = document.getElementById("empath-queue-clear-btn");
    var queueCloseBtn = document.getElementById("empath-queue-close-btn");
    var queueNowPlayingEl = document.getElementById("empath-queue-now-playing");
    var queueNowArtEl = document.getElementById("empath-queue-now-art");
    var queueNowTitleEl = document.getElementById("empath-queue-now-title");
    var queueNowArtistEl = document.getElementById("empath-queue-now-artist");
    var queueNowTimeEl = document.getElementById("empath-queue-now-time");
    var autoplayToggleEl = document.getElementById("empath-autoplay-toggle");
    var checkinsToggleEl = document.getElementById("empath-checkins-toggle");

    var checkinCardEl = document.getElementById("gentle-check-in");
    var checkinTrackEl = document.getElementById("empath-checkin-track");
    var checkinNoteEl = document.getElementById("empath-checkin-note");
    var checkinFeedbackEl = document.getElementById("empath-checkin-feedback");
    var checkinSaveBtn = document.getElementById("empath-checkin-save-btn");
    var checkinLaterBtn = document.getElementById("empath-checkin-later-btn");
    var checkinDismissBtn = document.getElementById("empath-checkin-dismiss-btn");
    var checkinMoodBtns = checkinCardEl
        ? checkinCardEl.querySelectorAll("[data-checkin-mood]")
        : [];

    var muteBtn = document.getElementById("empath-mute-btn");
    var volumeEl = document.getElementById("empath-volume");
    var volumeValueEl = document.getElementById("empath-volume-value");

    var selectionId = 0;
    var hasLoadedMetadata = false;
    var isScrubbing = false;
    var gestureAudioUnlocked = false;
    var isSilentGestureUnlock = false;
    var activeTrack = null;
    var queue = [];
    var history = [];
    var autoplayQueue = true;
    var autoRefillPaused = false;
    var refillInFlight = false;
    var refillRequestSeq = 0;
    var advanceOnRefillArrival = false;
    var lastRefillErrorAt = 0;
    var lastExhaustedSignature = "";
    var sessionTargetMood = "";
    var sessionAvoidedMoods = [];
    var moodPillRequestSeq = 0;
    var gentleCheckInsEnabled = true;

    /* Timestamp & Auto-Resume Fallback State */
    var RESUME_PERSIST_THROTTLE_MS = 500;
    var pendingRestoreTime = null;
    var pendingResumePlay = false;
    var lastTimePersistAt = 0;

    /* Cross-Page PJAX Container & Navigation State */
    var mainContentEl = document.getElementById("empath-main");
    var pjaxRequestSeq = 0;
    var pjaxAbortController = null;
    var currentPjaxPathKey = window.location.pathname + window.location.search;

    /* Gentle Check-In Cooldown & Eligibility State */
    var lastCheckInPromptAt = 0;
    var snoozedUntilByTrack = {};
    var answeredTracks = {};
    var dismissedTracks = {};
    var checkInTrackId = null;
    var checkInSelectedMoods = [];
    var checkInStatusInFlight = false;
    var checkInSaveInFlight = false;
    var checkInSaveSeq = 0;

    /* Actual-Listening Clock & Session Event Flags */
    var actualListenedSeconds = 0;
    var lastListeningTimestamp = null;
    var sessionEventsSent = {
        play_start: false,
        meaningful_listen: false,
        completion: false,
        early_skip: false,
        checkin_evaluated: false,
    };

    function getCsrfToken() {
        var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        if (match) {
            return decodeURIComponent(match[1]);
        }
        if (barCsrfToken && barCsrfToken !== "NOTPROVIDED") {
            return barCsrfToken;
        }
        var input = document.querySelector("input[name='csrfmiddlewaretoken']");
        return input && input.value ? input.value : "";
    }

    function readJsonResponse(resp) {
        return resp.text().then(function (rawText) {
            var parsed = null;
            if (rawText) {
                try {
                    parsed = JSON.parse(rawText);
                } catch (_err) {
                    parsed = null;
                }
            }
            return { ok: resp.ok, status: resp.status, body: parsed };
        });
    }

    function parsePositiveTrackId(rawId) {
        if (rawId === null || rawId === undefined || rawId === "" || typeof rawId === "boolean") {
            return null;
        }
        var num = Number(rawId);
        if (Number.isInteger(num) && num > 0) {
            return num;
        }
        return null;
    }

    function sanitizeHttpUrl(rawUrl) {
        if (typeof rawUrl !== "string") {
            return "";
        }
        var trimmed = rawUrl.trim();
        if (!trimmed) {
            return "";
        }
        try {
            var parsed = new URL(trimmed, window.location.origin);
            if (parsed.protocol === "http:" || parsed.protocol === "https:") {
                return parsed.href;
            }
        } catch (_err) {
            return "";
        }
        return "";
    }

    function formatTime(seconds) {
        if (!Number.isFinite(seconds) || seconds < 0) {
            return "0:00";
        }
        var whole = Math.floor(seconds);
        var mins = Math.floor(whole / 60);
        var secs = whole % 60;
        return mins + ":" + (secs < 10 ? "0" : "") + secs;
    }

    function setStatus(message, isError) {
        if (!statusEl) {
            return;
        }
        statusEl.textContent = message || "";
        statusEl.classList.toggle("is-error", Boolean(isError));
    }

    /* Actual-Listening Clock & Server Telemetry */
    function resetListeningSession() {
        actualListenedSeconds = 0;
        lastListeningTimestamp = null;
        checkInStatusInFlight = false;
        sessionEventsSent = {
            play_start: false,
            meaningful_listen: false,
            completion: false,
            early_skip: false,
            checkin_evaluated: false,
        };
    }

    function buildTrackEndpointUrl(templateUrl, trackId) {
        return String(templateUrl || "").replace("/0/", "/" + encodeURIComponent(String(trackId)) + "/");
    }

    function setCheckInFeedback(message, isError) {
        if (!checkinFeedbackEl) {
            return;
        }
        if (!message) {
            checkinFeedbackEl.textContent = "";
            checkinFeedbackEl.hidden = true;
            checkinFeedbackEl.classList.remove("is-error");
            return;
        }
        checkinFeedbackEl.textContent = message;
        checkinFeedbackEl.classList.toggle("is-error", Boolean(isError));
        checkinFeedbackEl.hidden = false;
    }

    function syncCheckInMoodButtons() {
        for (var i = 0; i < checkinMoodBtns.length; i += 1) {
            var btn = checkinMoodBtns[i];
            var slug = btn.getAttribute("data-checkin-mood") || "";
            var selected = checkInSelectedMoods.indexOf(slug) !== -1;
            btn.classList.toggle("is-selected", selected);
            btn.setAttribute("aria-pressed", selected ? "true" : "false");
        }
    }

    function hideGentleCheckIn(restoreTriggerFocus) {
        var hadFocusInside = Boolean(
            checkinCardEl && document.activeElement && checkinCardEl.contains(document.activeElement)
        );
        checkInTrackId = null;
        checkInSelectedMoods = [];
        syncCheckInMoodButtons();
        if (checkinNoteEl) {
            checkinNoteEl.value = "";
        }
        setCheckInFeedback("", false);
        if (checkinCardEl) {
            checkinCardEl.hidden = true;
        }
        if (restoreTriggerFocus && hadFocusInside) {
            var fallbackBtn = document.getElementById("empath-quick-feeling-btn") || playBtn;
            if (fallbackBtn && !fallbackBtn.disabled) {
                fallbackBtn.focus();
            }
        }
    }

    function openGentleCheckIn(track) {
        if (!checkinCardEl || !track || !track.id || !gentleCheckInsEnabled) {
            return;
        }
        checkInTrackId = track.id;
        checkInSelectedMoods = [];
        syncCheckInMoodButtons();
        if (checkinNoteEl) {
            checkinNoteEl.value = "";
        }
        if (checkinTrackEl) {
            checkinTrackEl.textContent = track.title + " — " + track.artist;
        }
        setCheckInFeedback("", false);
        checkinCardEl.hidden = false;
        lastCheckInPromptAt = Date.now();
        persistState();
    }

    function evaluateGentleCheckInEligibility() {
        if (!gentleCheckInsEnabled || !checkinCardEl || !checkinCardEl.hidden) {
            return;
        }
        if (!activeTrack || !activeTrack.id) {
            return;
        }
        if (actualListenedSeconds < CHECKIN_LISTEN_THRESHOLD_SEC) {
            return;
        }
        if (checkInStatusInFlight || sessionEventsSent.checkin_evaluated) {
            return;
        }

        var trackId = activeTrack.id;
        var key = String(trackId);
        if (answeredTracks[key] || dismissedTracks[key]) {
            sessionEventsSent.checkin_evaluated = true;
            return;
        }

        var now = Date.now();
        var snoozedUntil = Number(snoozedUntilByTrack[key] || 0);
        if (snoozedUntil > now) {
            return;
        }
        if (lastCheckInPromptAt > 0 && now - lastCheckInPromptAt < CHECKIN_GLOBAL_COOLDOWN_MS) {
            return;
        }

        checkInStatusInFlight = true;
        sessionEventsSent.checkin_evaluated = true;
        var statusUrl = buildTrackEndpointUrl(checkinStatusTemplate, trackId);

        fetch(statusUrl, {
            method: "GET",
            credentials: "same-origin",
            headers: { Accept: "application/json" },
        })
            .then(function (resp) {
                if (!resp.ok) {
                    throw new Error("HTTP " + resp.status);
                }
                return resp.json();
            })
            .then(function (data) {
                checkInStatusInFlight = false;
                if (!data || data.has_feeling) {
                    answeredTracks[key] = true;
                    persistState();
                    return;
                }
                if (
                    gentleCheckInsEnabled &&
                    activeTrack &&
                    activeTrack.id === trackId &&
                    !dismissedTracks[key] &&
                    Number(snoozedUntilByTrack[key] || 0) <= Date.now()
                ) {
                    openGentleCheckIn(activeTrack);
                }
            })
            .catch(function () {
                checkInStatusInFlight = false;
            });
    }

    function submitQuickFeeling() {
        if (checkInSaveInFlight || !checkInTrackId) {
            return;
        }
        var noteText = checkinNoteEl ? checkinNoteEl.value.trim() : "";
        if (checkInSelectedMoods.length === 0 && !noteText) {
            setCheckInFeedback("Pick at least one mood or write a short note first.", true);
            return;
        }
        if (checkInSelectedMoods.length > 3) {
            setCheckInFeedback("Please select up to 3 moods.", true);
            return;
        }
        if (noteText.length > 240) {
            setCheckInFeedback("Note must be 240 characters or fewer.", true);
            return;
        }

        var targetTrackId = checkInTrackId;
        var capturedSaveSeq = ++checkInSaveSeq;
        checkInSaveInFlight = true;
        if (checkinSaveBtn) {
            checkinSaveBtn.disabled = true;
            checkinSaveBtn.textContent = "Saving...";
        }

        fetch(buildTrackEndpointUrl(quickFeelingTemplate, targetTrackId), {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                Accept: "application/json",
                "X-CSRFToken": getCsrfToken(),
            },
            body: JSON.stringify({
                mood_slugs: checkInSelectedMoods.slice(0, 3),
                note: noteText,
            }),
        })
            .then(readJsonResponse)
            .then(function (res) {
                var isOkStatus = res.body && (res.body.status === "ok" || res.body.status === "queued");
                if (!res.ok || !isOkStatus) {
                    if (capturedSaveSeq === checkInSaveSeq && checkInTrackId === targetTrackId) {
                        var msg =
                            (res.body && res.body.message) ||
                            "Could not save your feeling right now.";
                        setCheckInFeedback(msg, true);
                    }
                    return;
                }
                answeredTracks[String(targetTrackId)] = true;
                persistState();
                if (checkInTrackId === targetTrackId) {
                    hideGentleCheckIn(false);
                }
                if (res.body.queued) {
                    if (activeTrack && activeTrack.id === targetTrackId) {
                        setStatus("Meaning saved offline — will sync soon", false);
                    }
                    document.dispatchEvent(new CustomEvent("empathtune:outbox-updated"));
                } else if (activeTrack && activeTrack.id === targetTrackId) {
                    setStatus("Personal meaning saved ✓", false);
                }
            })
            .catch(function () {
                if (capturedSaveSeq === checkInSaveSeq && checkInTrackId === targetTrackId) {
                    setCheckInFeedback("Network error while saving. Playback continues.", true);
                }
            })
            .finally(function () {
                checkInSaveInFlight = false;
                if (checkinSaveBtn) {
                    checkinSaveBtn.disabled = false;
                    checkinSaveBtn.textContent = "Save";
                }
            });
    }

    function postListeningEvent(track, eventType, secondsValue) {
        if (!track || !track.id || !eventsUrl) {
            return;
        }
        var clampedSeconds = Math.max(0, Math.min(3600, Math.round(secondsValue || 0)));
        try {
            fetch(eventsUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
                body: JSON.stringify({
                    track_id: track.id,
                    event_type: eventType,
                    listened_seconds: clampedSeconds,
                }),
            })
                .then(function (resp) {
                    if (resp && resp.status === 202) {
                        document.dispatchEvent(new CustomEvent("empathtune:outbox-updated"));
                    }
                })
                .catch(function () {
                    /* Silent telemetry failure so playback never breaks */
                });
        } catch (_err) {
            /* Ignore fetch unavailability */
        }
    }

    function tickActualListeningClock() {
        if (!activeTrack || !activeTrack.previewUrl) {
            lastListeningTimestamp = null;
            return;
        }
        if (audio.paused || audio.ended || audio.seeking || isScrubbing) {
            lastListeningTimestamp = null;
            return;
        }
        var now = Date.now();
        if (lastListeningTimestamp !== null) {
            var delta = (now - lastListeningTimestamp) / 1000;
            if (delta > 0 && delta <= 1.5) {
                actualListenedSeconds += delta;
            }
        }
        lastListeningTimestamp = now;

        if (!sessionEventsSent.meaningful_listen && actualListenedSeconds >= 10) {
            sessionEventsSent.meaningful_listen = true;
            postListeningEvent(activeTrack, "meaningful_listen", actualListenedSeconds);
        }

        if (actualListenedSeconds >= CHECKIN_LISTEN_THRESHOLD_SEC) {
            evaluateGentleCheckInEligibility();
        }

        if (
            !sessionEventsSent.completion &&
            hasLoadedMetadata &&
            Number.isFinite(audio.duration) &&
            audio.duration > 0 &&
            actualListenedSeconds >= audio.duration * 0.85
        ) {
            sessionEventsSent.completion = true;
            postListeningEvent(activeTrack, "completion", actualListenedSeconds);
        }
    }

    window.setInterval(tickActualListeningClock, 250);

    function renderArtwork(artworkUrl, title) {
        if (!artworkWrapEl) {
            return;
        }
        artworkWrapEl.textContent = "";
        var safeArt = sanitizeHttpUrl(artworkUrl);
        if (!safeArt) {
            artworkWrapEl.textContent = "♪";
            return;
        }
        var img = document.createElement("img");
        img.className = "empath-player__artwork-img";
        img.src = safeArt;
        img.alt = title ? title + " artwork" : "Track artwork";
        img.loading = "lazy";
        img.addEventListener("error", function () {
            artworkWrapEl.textContent = "♪";
        });
        artworkWrapEl.appendChild(img);
    }

    function renderAttribution(provider, storeUrl) {
        var safeStore = sanitizeHttpUrl(storeUrl);
        var normalizedProvider = (provider || "").trim().toLowerCase();
        var showItunesAttribution = normalizedProvider === "itunes" || Boolean(safeStore);

        if (attributionTextEl) {
            attributionTextEl.textContent = showItunesAttribution ? ITUNES_ATTRIBUTION : "";
            attributionTextEl.hidden = !showItunesAttribution;
        }

        if (storeLinkEl) {
            if (safeStore) {
                storeLinkEl.href = safeStore;
                storeLinkEl.target = "_blank";
                storeLinkEl.rel = "noopener noreferrer";
                storeLinkEl.hidden = false;
            } else {
                storeLinkEl.removeAttribute("href");
                storeLinkEl.hidden = true;
            }
        }

        if (attributionRowEl) {
            attributionRowEl.hidden = !showItunesAttribution && !safeStore;
        }
    }

    function syncTriggerHighlights() {
        var currentUrl = activeTrack ? activeTrack.previewUrl : "";
        var isPlaying = !audio.paused && !audio.ended && Boolean(currentUrl);
        var triggers = document.querySelectorAll("[data-play-track]");
        for (var i = 0; i < triggers.length; i += 1) {
            var btn = triggers[i];
            var btnUrl = sanitizeHttpUrl(btn.getAttribute("data-preview-url") || "");
            var matches = Boolean(currentUrl && btnUrl && btnUrl === currentUrl);
            btn.classList.toggle("is-active-track", matches);
            btn.setAttribute("aria-pressed", matches && isPlaying ? "true" : "false");
        }
    }

    function updateTransportUI() {
        var hasPlayableTrack = Boolean(activeTrack && activeTrack.previewUrl);
        var isPlaying = hasPlayableTrack && !audio.paused && !audio.ended;

        document.body.classList.toggle("is-playing", isPlaying);

        if (playBtn) {
            playBtn.disabled = !hasPlayableTrack;
            playBtn.textContent = isPlaying ? "❚❚" : "▶";
            playBtn.setAttribute("aria-label", isPlaying ? "Pause preview" : "Play preview");
        }
        if (replayBtn) {
            replayBtn.disabled = !hasPlayableTrack;
        }
        if (nextBtn) {
            nextBtn.disabled = queue.length === 0 && !(autoplayQueue && refillInFlight);
        }
        if (prevBtn) {
            prevBtn.disabled = history.length === 0 && !hasPlayableTrack;
        }
        syncTriggerHighlights();
    }

    function formatQueueReasonBadge(rawReason) {
        var text = typeof rawReason === "string" ? rawReason.trim() : "";
        if (!text) {
            return "";
        }
        if (/^queued\b/i.test(text)) {
            return text;
        }
        var lower = text.toLowerCase();
        if (lower === "matches your saved feeling") {
            return "Queued because it matches your saved feeling";
        }
        if (lower === "one of your favorites") {
            return "Queued because it's one of your favorites";
        }
        if (lower === "similar vibe to current track") {
            return "Queued because of a similar vibe";
        }
        if (lower === "more from this artist") {
            return "Queued because of artist continuity";
        }
        if (lower === "played & replayed by you") {
            return "Queued because you replayed this";
        }
        if (lower === "fresh catalog discovery") {
            return "Queued because it's a fresh discovery";
        }
        if (lower === "recommended for this mood") {
            return "Recommended for this mood";
        }
        if (lower === "often queued next") {
            return "Often queued next";
        }
        if (lower === "suggested for you") {
            return "Suggested for you";
        }
        if (/^matches your\b/i.test(text)) {
            return "Queued because it " + text.charAt(0).toLowerCase() + text.slice(1);
        }
        return "Queued because: " + text;
    }

    function stripAutoQueuedTracks() {
        var manualOnly = [];
        for (var i = 0; i < queue.length; i += 1) {
            if (queue[i] && !queue[i].isAuto) {
                manualOnly.push(queue[i]);
            }
        }
        queue = manualOnly;
    }

    function countAutoQueuedTracks() {
        var total = 0;
        for (var i = 0; i < queue.length; i += 1) {
            if (queue[i] && queue[i].isAuto) {
                total += 1;
            }
        }
        return total;
    }

    function findManualInsertionIndex() {
        for (var i = 0; i < queue.length; i += 1) {
            if (queue[i] && queue[i].isAuto) {
                return i;
            }
        }
        return queue.length;
    }

    function syncQueueRefillStatusUI() {
        if (!queueRefillStatusEl) {
            return;
        }
        if (refillInFlight) {
            queueRefillStatusEl.textContent = "Finding songs for Up Next...";
            queueRefillStatusEl.hidden = false;
            return;
        }
        if (autoplayQueue && autoRefillPaused && queue.length === 0) {
            queueRefillStatusEl.textContent = "Autoplay paused until you play a track or turn Autoplay back on.";
            queueRefillStatusEl.hidden = false;
            return;
        }
        queueRefillStatusEl.textContent = "";
        queueRefillStatusEl.hidden = true;
    }

    function updateVolumeUI() {
        var effectiveMuted = audio.muted || audio.volume === 0;
        var effectiveLevel = effectiveMuted ? 0 : audio.volume;
        if (muteBtn) {
            muteBtn.textContent = effectiveMuted ? "🔇" : "🔊";
            muteBtn.setAttribute("aria-pressed", effectiveMuted ? "true" : "false");
            muteBtn.setAttribute("aria-label", effectiveMuted ? "Unmute audio" : "Mute audio");
        }
        if (volumeEl) {
            volumeEl.value = String(effectiveLevel);
        }
        if (volumeValueEl) {
            volumeValueEl.textContent = Math.round(effectiveLevel * 100) + "%";
        }
    }

    function resetTimelineUI() {
        hasLoadedMetadata = false;
        if (currentTimeEl) {
            currentTimeEl.textContent = "0:00";
        }
        if (durationEl) {
            durationEl.textContent = "0:30";
        }
        if (seekEl) {
            seekEl.value = "0";
            seekEl.max = "30";
            seekEl.disabled = true;
        }
    }

    function renderQueueUI(focusTarget) {
        var autoCount = countAutoQueuedTracks();
        if (queueCountEl) {
            queueCountEl.textContent = String(queue.length);
        }
        if (queueSummaryEl) {
            queueSummaryEl.textContent =
                autoCount > 0
                    ? queue.length + " queued · " + autoCount + " auto"
                    : queue.length + " queued";
        }
        if (queueClearBtn) {
            queueClearBtn.disabled = queue.length === 0;
        }
        if (autoplayToggleEl) {
            autoplayToggleEl.checked = autoplayQueue;
        }
        if (checkinsToggleEl) {
            checkinsToggleEl.checked = gentleCheckInsEnabled;
        }
        syncQueueRefillStatusUI();
        if (!queueListEl) {
            updateTransportUI();
            return;
        }

        var desiredFocus = focusTarget || null;
        if (!desiredFocus && document.activeElement && queueListEl.contains(document.activeElement)) {
            var activeControl = document.activeElement.getAttribute("data-queue-control") || "";
            var activeRow = document.activeElement.closest("[data-queue-index]");
            if (activeRow) {
                desiredFocus = {
                    index: Number(activeRow.getAttribute("data-queue-index")),
                    control: activeControl || "main",
                };
            }
        }

        queueListEl.textContent = "";
        if (queue.length === 0) {
            var emptyDiv = document.createElement("div");
            emptyDiv.className = "empath-queue-empty";
            emptyDiv.textContent =
                'Your Up Next queue is empty. Click "+ Queue" or "Play Next" on any playable track to line up previews.';
            queueListEl.appendChild(emptyDiv);
            if (desiredFocus && queueCloseBtn) {
                queueCloseBtn.focus();
            }
            updateTransportUI();
            return;
        }

        queue.forEach(function (item, idx) {
            var row = document.createElement("div");
            row.className = "empath-queue-item" + (item.isAuto ? " is-auto-queued" : "");
            row.setAttribute("data-queue-index", String(idx));

            var mainBtn = document.createElement("button");
            mainBtn.type = "button";
            mainBtn.className = "empath-queue-item__main";
            mainBtn.setAttribute("data-queue-control", "main");
            mainBtn.setAttribute("aria-label", "Play queued track " + item.title);
            mainBtn.addEventListener("click", function () {
                var selected = queue.splice(idx, 1)[0];
                if (activeTrack && activeTrack.previewUrl) {
                    pushHistory(activeTrack);
                }
                renderQueueUI();
                persistState();
                loadTrack(selected, true);
                if (autoplayQueue && !autoRefillPaused && queue.length < AUTO_REFILL_THRESHOLD) {
                    maybeRefillQueue("low_queue");
                }
            });

            var indexSpan = document.createElement("span");
            indexSpan.className = "empath-queue-item__index";
            indexSpan.textContent = String(idx + 1) + ".";

            var thumbEl = document.createElement("div");
            thumbEl.className = "empath-queue-item__art";
            thumbEl.setAttribute("aria-hidden", "true");
            var safeItemArt = sanitizeHttpUrl(item.artworkUrl);
            if (safeItemArt) {
                var thumbImg = document.createElement("img");
                thumbImg.src = safeItemArt;
                thumbImg.alt = "";
                thumbImg.loading = "lazy";
                thumbImg.addEventListener("error", function () {
                    thumbEl.textContent = "♪";
                });
                thumbEl.appendChild(thumbImg);
            } else {
                thumbEl.textContent = "♪";
            }

            var textWrap = document.createElement("div");
            textWrap.className = "empath-queue-item__text";

            var titleDiv = document.createElement("div");
            titleDiv.className = "empath-queue-item__title";
            titleDiv.textContent = item.title;

            var artistDiv = document.createElement("div");
            artistDiv.className = "empath-queue-item__artist";
            artistDiv.textContent = item.artist;

            textWrap.appendChild(titleDiv);
            textWrap.appendChild(artistDiv);

            if (item.isAuto && item.reason) {
                var reasonText = formatQueueReasonBadge(item.reason);
                var reasonPill = document.createElement("span");
                reasonPill.className = "empath-queue-reason-pill";
                reasonPill.setAttribute("data-queue-reason", item.reason);
                reasonPill.title = reasonText;
                reasonPill.textContent = reasonText;
                textWrap.appendChild(reasonPill);
            }

            mainBtn.appendChild(indexSpan);
            mainBtn.appendChild(thumbEl);
            mainBtn.appendChild(textWrap);

            var actionsWrap = document.createElement("div");
            actionsWrap.className = "empath-queue-item__actions";

            var upBtn = document.createElement("button");
            upBtn.type = "button";
            upBtn.className = "empath-queue-mini-btn";
            upBtn.setAttribute("data-queue-control", "up");
            upBtn.textContent = "↑";
            upBtn.disabled = idx === 0;
            upBtn.setAttribute("aria-label", "Move up");
            upBtn.addEventListener("click", function () {
                moveQueueItem(idx, -1);
            });

            var downBtn = document.createElement("button");
            downBtn.type = "button";
            downBtn.className = "empath-queue-mini-btn";
            downBtn.setAttribute("data-queue-control", "down");
            downBtn.textContent = "↓";
            downBtn.disabled = idx === queue.length - 1;
            downBtn.setAttribute("aria-label", "Move down");
            downBtn.addEventListener("click", function () {
                moveQueueItem(idx, 1);
            });

            var removeBtn = document.createElement("button");
            removeBtn.type = "button";
            removeBtn.className = "empath-queue-mini-btn";
            removeBtn.setAttribute("data-queue-control", "remove");
            removeBtn.textContent = "×";
            removeBtn.setAttribute("aria-label", "Remove from queue");
            removeBtn.addEventListener("click", function () {
                removeFromQueue(idx);
            });

            actionsWrap.appendChild(upBtn);
            actionsWrap.appendChild(downBtn);
            actionsWrap.appendChild(removeBtn);

            row.appendChild(mainBtn);
            row.appendChild(actionsWrap);
            queueListEl.appendChild(row);
        });

        if (desiredFocus && Number.isInteger(desiredFocus.index) && queue.length > 0) {
            var clampedFocusIdx = Math.max(0, Math.min(queue.length - 1, desiredFocus.index));
            var targetRow = queueListEl.querySelector('[data-queue-index="' + clampedFocusIdx + '"]');
            if (targetRow) {
                var candidateControl = targetRow.querySelector(
                    '[data-queue-control="' + (desiredFocus.control || "main") + '"]'
                );
                if (!candidateControl || candidateControl.disabled) {
                    var fallbackOrder = ["up", "down", "remove", "main"];
                    for (var fIdx = 0; fIdx < fallbackOrder.length; fIdx += 1) {
                        var altBtn = targetRow.querySelector('[data-queue-control="' + fallbackOrder[fIdx] + '"]');
                        if (altBtn && !altBtn.disabled) {
                            candidateControl = altBtn;
                            break;
                        }
                    }
                }
                if (candidateControl && typeof candidateControl.focus === "function") {
                    candidateControl.focus();
                }
            }
        }

        updateTransportUI();
    }

    function persistState() {
        if (isLoggingOut || isResettingState || activeUserId === "anon") {
            return;
        }
        try {
            var rawCurrentTime = Number.isFinite(audio.currentTime) ? Math.max(0, audio.currentTime) : 0;
            var resolvedTime =
                pendingRestoreTime !== null && pendingRestoreTime > 0 && rawCurrentTime === 0
                    ? pendingRestoreTime
                    : rawCurrentTime;
            if (audio.ended) {
                resolvedTime = 0;
            }
            var isCurrentlyPlaying = Boolean(
                activeTrack &&
                    activeTrack.previewUrl &&
                    !audio.ended &&
                    (!audio.paused || pendingResumePlay)
            );
            var boundedQueue = queue.slice(0, MAX_QUEUE_ITEMS);
            var payload = {
                userId: activeUserId,
                track: activeTrack,
                currentTime: resolvedTime,
                wasPlaying: isCurrentlyPlaying,
                queue: boundedQueue,
                history: history.slice(0, MAX_HISTORY_ITEMS),
                autoplayQueue: autoplayQueue,
                autoRefillPaused: autoRefillPaused,
                sessionTargetMood: sessionTargetMood,
                sessionAvoidedMoods: sessionAvoidedMoods.slice(0, 6),
                gentleCheckInsEnabled: gentleCheckInsEnabled,
                lastCheckInPromptAt: lastCheckInPromptAt,
                snoozedUntilByTrack: snoozedUntilByTrack,
                answeredTracks: answeredTracks,
                dismissedTracks: dismissedTracks,
                volume: audio.volume,
                muted: audio.muted,
            };
            safeSetStorageItem(ACTIVE_USER_STORAGE_KEY, activeUserId);
            safeSetStorageItem(STORAGE_KEY, JSON.stringify(payload));
            safeSetStorageItem(QUEUE_STORAGE_KEY, JSON.stringify(boundedQueue));
        } catch (_err) {
            /* sessionStorage unavailable or quota exceeded */
        }
    }

    function resetPlayerToEmptyState() {
        isResettingState = true;
        try {
            ++selectionId;
            ++refillRequestSeq;
            ++moodPillRequestSeq;
            refillInFlight = false;
            isSilentGestureUnlock = false;

            activeTrack = null;
            queue = [];
            history = [];
            autoplayQueue = true;
            autoRefillPaused = false;
            advanceOnRefillArrival = false;
            lastExhaustedSignature = "";
            sessionTargetMood = "";
            sessionAvoidedMoods = [];
            pendingRestoreTime = null;
            pendingResumePlay = false;
            lastCheckInPromptAt = 0;
            snoozedUntilByTrack = {};
            answeredTracks = {};
            dismissedTracks = {};

            audio.pause();
            audio.removeAttribute("src");
            try {
                audio.currentTime = 0;
            } catch (_timeErr) {
                /* Ignore reset seek errors when no media is loaded */
            }
            if (typeof audio.load === "function") {
                audio.load();
            }

            if (titleEl) {
                titleEl.textContent = "Select a track to preview";
            }
            if (artistEl) {
                artistEl.textContent = "Ready to preview";
            }
            renderArtwork("", "");
            renderAttribution("", "");
            syncQueueNowPlaying(null, 0, 30);
            resetTimelineUI();
            resetListeningSession();
            hideGentleCheckIn(false);
            setQueuePanelOpen(false, false);
            setStatus("Ready", false);
            updateVolumeUI();
            renderQueueUI();
        } finally {
            isResettingState = false;
        }
    }

    function handleLogoutReset() {
        isLoggingOut = true;
        resetPlayerToEmptyState();
        purgePlayerSessionStorage();
        safeRemoveStorageItem(ACTIVE_USER_STORAGE_KEY);
    }

    function pushHistory(track) {
        if (!track || !track.previewUrl) {
            return;
        }
        if (history.length > 0 && isSameTrack(history[history.length - 1], track)) {
            return;
        }
        history.push(track);
        if (history.length > MAX_HISTORY_ITEMS) {
            history.shift();
        }
    }

    function isSameTrack(a, b) {
        if (!a || !b) {
            return false;
        }
        if (a.id && b.id) {
            return a.id === b.id;
        }
        return Boolean(a.previewUrl && b.previewUrl && a.previewUrl === b.previewUrl);
    }

    function normalizeTrackInput(raw) {
        var item = raw || {};
        var id = parsePositiveTrackId(item.id !== undefined ? item.id : item.trackId);
        var title = String(item.title || "Untitled Track").trim();
        var artist = String(item.artist || "Unknown Artist").trim();
        var album = String(item.album || "").trim();
        var genre = String(item.genre || "").trim();
        var provider = String(item.provider || item.source_provider || "curator").trim().toLowerCase();
        var artworkUrl = sanitizeHttpUrl(item.artworkUrl || item.artwork_url || "");
        var storeUrl = sanitizeHttpUrl(item.storeUrl || item.store_url || "");
        var previewUrl = sanitizeHttpUrl(item.previewUrl || item.preview_url || "");

        var isAuto = Boolean(item.isAuto || item.is_auto);
        var reason = typeof item.reason === "string" ? item.reason.trim().slice(0, 120) : "";

        // Respect Apple Music / iTunes capability rule: require store_url when provider is itunes
        if (provider === "itunes" && !storeUrl) {
            previewUrl = "";
        }

        return {
            id: id,
            title: title,
            artist: artist,
            album: album,
            genre: genre,
            artworkUrl: artworkUrl,
            previewUrl: previewUrl,
            provider: provider,
            storeUrl: storeUrl,
            isAuto: isAuto,
            reason: isAuto ? reason : "",
        };
    }

    function getActiveMoodSlug() {
        try {
            var moodParam = new URLSearchParams(window.location.search).get("mood") || "";
            var cleanedParam = moodParam.trim().toLowerCase().slice(0, 30);
            if (cleanedParam) {
                return cleanedParam;
            }
        } catch (_err) {
            /* Ignore malformed search query */
        }
        return sessionTargetMood || "";
    }

    function collectExcludedTrackIds() {
        var seen = Object.create(null);
        var ids = [];
        function addId(rawId) {
            var parsed = parsePositiveTrackId(rawId);
            if (parsed && !seen[parsed]) {
                seen[parsed] = true;
                ids.push(parsed);
            }
        }
        if (activeTrack && activeTrack.id) {
            addId(activeTrack.id);
        }
        for (var i = 0; i < queue.length; i += 1) {
            if (queue[i] && queue[i].id) {
                addId(queue[i].id);
            }
        }
        for (var j = 0; j < history.length; j += 1) {
            if (history[j] && history[j].id) {
                addId(history[j].id);
            }
        }
        return ids;
    }

    function collectTailArtists() {
        var artists = [];
        if (queue.length > 0) {
            var startIdx = Math.max(0, queue.length - 3);
            for (var i = startIdx; i < queue.length; i += 1) {
                if (queue[i] && queue[i].artist) {
                    artists.push(queue[i].artist);
                }
            }
        } else if (activeTrack && activeTrack.artist) {
            artists.push(activeTrack.artist);
        }
        return artists;
    }

    function appendAutoRefillTracks(rawTracks) {
        if (!Array.isArray(rawTracks) || !rawTracks.length) {
            return 0;
        }
        var added = 0;
        for (var i = 0; i < rawTracks.length; i += 1) {
            if (queue.length >= MAX_QUEUE_ITEMS) {
                break;
            }
            var rawItem = rawTracks[i] || {};
            var normalized = normalizeTrackInput({
                id: rawItem.id,
                title: rawItem.title,
                artist: rawItem.artist,
                album: rawItem.album,
                genre: rawItem.genre,
                artwork_url: rawItem.artwork_url,
                preview_url: rawItem.preview_url,
                source_provider: rawItem.source_provider,
                store_url: rawItem.store_url,
                is_auto: true,
                reason: rawItem.reason || "Fresh catalog discovery",
            });
            if (!normalized.previewUrl) {
                continue;
            }
            if (activeTrack && isSameTrack(activeTrack, normalized)) {
                continue;
            }
            var duplicate = false;
            for (var qIdx = 0; qIdx < queue.length; qIdx += 1) {
                if (isSameTrack(queue[qIdx], normalized)) {
                    duplicate = true;
                    break;
                }
            }
            if (duplicate) {
                continue;
            }
            // Auto-retrieved tracks strictly append at the tail, after all manual items
            queue.push(normalized);
            added += 1;
        }
        return added;
    }

    function buildRefillSignature() {
        var seedIdPart = activeTrack && activeTrack.id ? String(activeTrack.id) : "0";
        var seedTextPart = activeTrack
            ? (activeTrack.title || "") + "::" + (activeTrack.artist || "") + "::" + (activeTrack.genre || "")
            : "";
        return seedIdPart + "|" + seedTextPart + "|" + queue.length + "|" + getActiveMoodSlug();
    }

    function maybeRefillQueue(triggerReason, options) {
        var opts = options || {};
        if (!autoplayQueue || autoRefillPaused || !queueRefillUrl) {
            return Promise.resolve(false);
        }
        if (queue.length >= MAX_QUEUE_ITEMS) {
            return Promise.resolve(false);
        }
        if (refillInFlight && !opts.supersedeInFlight) {
            if (opts.playFirstOnArrival) {
                advanceOnRefillArrival = true;
            }
            return Promise.resolve(false);
        }

        var autoCount = countAutoQueuedTracks();
        var needsRefill =
            queue.length < AUTO_REFILL_THRESHOLD ||
            (triggerReason === "seed_play" && autoCount === 0);
        if (!needsRefill) {
            return Promise.resolve(false);
        }

        var isExplicitTrigger =
            triggerReason === "seed_play" || triggerReason === "autoplay_toggled";
        if (
            !isExplicitTrigger &&
            lastRefillErrorAt > 0 &&
            Date.now() - lastRefillErrorAt < REFILL_ERROR_COOLDOWN_MS
        ) {
            return Promise.resolve(false);
        }

        var seedTrackId = activeTrack && activeTrack.id ? activeTrack.id : null;
        var seedTitle = activeTrack && activeTrack.title ? activeTrack.title : "";
        var seedArtist = activeTrack && activeTrack.artist ? activeTrack.artist : "";
        var seedGenre = activeTrack && activeTrack.genre ? activeTrack.genre : "";
        var targetMood = getActiveMoodSlug();
        var avoidedMoods = sessionAvoidedMoods.slice();
        var stateSignature = buildRefillSignature() + "|" + avoidedMoods.join(",");
        if (!isExplicitTrigger && lastExhaustedSignature && lastExhaustedSignature === stateSignature) {
            return Promise.resolve(false);
        }

        var requestedLimit = Math.max(
            1,
            Math.min(AUTO_REFILL_BATCH_LIMIT, MAX_QUEUE_ITEMS - queue.length)
        );
        var currentRefillSeq = ++refillRequestSeq;
        refillInFlight = true;
        if (opts.playFirstOnArrival) {
            advanceOnRefillArrival = true;
        }
        syncQueueRefillStatusUI();
        updateTransportUI();

        return fetch(queueRefillUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                Accept: "application/json",
                "X-CSRFToken": getCsrfToken(),
            },
            body: JSON.stringify({
                seed_track_id: seedTrackId,
                seed_title: seedTitle,
                seed_artist: seedArtist,
                seed_genre: seedGenre,
                excluded_ids: collectExcludedTrackIds(),
                existing_artists: collectTailArtists(),
                target_mood: targetMood,
                avoided_moods: avoidedMoods,
                limit: requestedLimit,
            }),
        })
            .then(readJsonResponse)
            .then(function (res) {
                if (!res.ok || !res.body) {
                    throw new Error("HTTP " + res.status);
                }
                var data = res.body;
                if (currentRefillSeq !== refillRequestSeq) {
                    return false;
                }
                refillInFlight = false;
                var shouldAdvanceNow = Boolean(opts.playFirstOnArrival || advanceOnRefillArrival);
                advanceOnRefillArrival = false;

                if (!autoplayQueue || autoRefillPaused) {
                    syncQueueRefillStatusUI();
                    updateTransportUI();
                    return false;
                }
                var fetchedTracks = data && Array.isArray(data.tracks) ? data.tracks : [];
                var addedCount = appendAutoRefillTracks(fetchedTracks);
                if (addedCount === 0) {
                    lastExhaustedSignature = buildRefillSignature();
                    syncQueueRefillStatusUI();
                    updateTransportUI();
                    return false;
                }
                lastExhaustedSignature = "";
                renderQueueUI();
                persistState();
                if (shouldAdvanceNow && queue.length > 0) {
                    playNext(false);
                }
                return true;
            })
            .catch(function () {
                if (currentRefillSeq !== refillRequestSeq) {
                    return false;
                }
                refillInFlight = false;
                advanceOnRefillArrival = false;
                lastRefillErrorAt = Date.now();
                syncQueueRefillStatusUI();
                updateTransportUI();
                return false;
            });
    }

    function enqueueTrack(rawTrack, options) {
        var opts = options || {};
        var playNextFlag = Boolean(opts.next);
        var track = normalizeTrackInput(rawTrack);
        // Manual queue actions always pin ahead of auto-retrieved items
        track.isAuto = false;
        track.reason = "";

        if (!track.previewUrl) {
            setStatus("Cannot queue track without an audio preview", true);
            return false;
        }

        var existingIdx = -1;
        for (var i = 0; i < queue.length; i += 1) {
            if (isSameTrack(queue[i], track)) {
                existingIdx = i;
                break;
            }
        }

        if (existingIdx !== -1) {
            var existingItem = queue[existingIdx];
            if (!existingItem.id && track.id) {
                existingItem.id = track.id;
            }
            if (existingItem.isAuto) {
                existingItem.isAuto = false;
                existingItem.reason = "";
                queue.splice(existingIdx, 1);
                if (playNextFlag) {
                    queue.unshift(existingItem);
                    setStatus('Playing next: "' + existingItem.title + '"', false);
                } else {
                    queue.splice(findManualInsertionIndex(), 0, existingItem);
                    setStatus('Pinned to queue: "' + existingItem.title + '"', false);
                }
            } else if (playNextFlag && existingIdx !== 0) {
                queue.splice(existingIdx, 1);
                queue.unshift(existingItem);
                setStatus('Moved next: "' + existingItem.title + '"', false);
            } else {
                setStatus('Already in Up Next: "' + existingItem.title + '"', false);
            }
            renderQueueUI();
            persistState();
            return true;
        }

        if (queue.length >= MAX_QUEUE_ITEMS) {
            if (playNextFlag || countAutoQueuedTracks() > 0) {
                queue.pop();
            } else {
                setStatus("Queue full (50 tracks max)", true);
                return false;
            }
        }

        if (playNextFlag) {
            queue.unshift(track);
            setStatus('Playing next: "' + track.title + '"', false);
        } else {
            queue.splice(findManualInsertionIndex(), 0, track);
            setStatus('Queued: "' + track.title + '"', false);
        }

        renderQueueUI();
        persistState();
        return true;
    }

    function removeFromQueue(index) {
        if (index < 0 || index >= queue.length) {
            return;
        }
        var hadQueueFocus = Boolean(
            queueListEl && document.activeElement && queueListEl.contains(document.activeElement)
        );
        queue.splice(index, 1);
        renderQueueUI(hadQueueFocus ? { index: Math.min(index, Math.max(0, queue.length - 1)), control: "remove" } : null);
        persistState();
        if (autoplayQueue && !autoRefillPaused && queue.length < AUTO_REFILL_THRESHOLD) {
            maybeRefillQueue("low_queue");
        }
    }

    function moveQueueItem(index, offset) {
        var targetIndex = index + offset;
        if (index < 0 || index >= queue.length || targetIndex < 0 || targetIndex >= queue.length) {
            return;
        }
        var hadQueueFocus = Boolean(
            queueListEl && document.activeElement && queueListEl.contains(document.activeElement)
        );
        var moved = queue.splice(index, 1)[0];
        queue.splice(targetIndex, 0, moved);
        // If user manually moves an auto track ahead of a manual item, promote it to manual
        if (moved && moved.isAuto && targetIndex < queue.length - 1 && queue[targetIndex + 1] && !queue[targetIndex + 1].isAuto) {
            moved.isAuto = false;
            moved.reason = "";
        }
        renderQueueUI(
            hadQueueFocus
                ? { index: targetIndex, control: offset < 0 ? "up" : "down" }
                : null
        );
        persistState();
    }

    function clearQueue() {
        queue = [];
        autoRefillPaused = true;
        advanceOnRefillArrival = false;
        renderQueueUI();
        persistState();
        setStatus("Queue cleared", false);
    }

    function playNext(fromUserAction) {
        tickActualListeningClock();
        if (
            fromUserAction &&
            activeTrack &&
            sessionEventsSent.play_start &&
            !sessionEventsSent.completion &&
            !sessionEventsSent.early_skip &&
            actualListenedSeconds < 8
        ) {
            sessionEventsSent.early_skip = true;
            postListeningEvent(activeTrack, "early_skip", actualListenedSeconds);
        }

        if (queue.length === 0) {
            if (autoplayQueue && !autoRefillPaused) {
                if (refillInFlight) {
                    advanceOnRefillArrival = true;
                    setStatus("Loading Up Next...", false);
                    return true;
                }
                maybeRefillQueue("low_queue", { playFirstOnArrival: Boolean(fromUserAction) });
            }
            setStatus("End of Up Next queue", false);
            updateTransportUI();
            return false;
        }

        if (activeTrack && activeTrack.previewUrl) {
            pushHistory(activeTrack);
        }
        var nextItem = queue.shift();
        renderQueueUI();
        persistState();
        loadTrack(nextItem, true);
        if (autoplayQueue && !autoRefillPaused && queue.length < AUTO_REFILL_THRESHOLD) {
            maybeRefillQueue("low_queue");
        }
        return true;
    }

    function playPrevious() {
        tickActualListeningClock();
        if (activeTrack && activeTrack.previewUrl && audio.currentTime > 3) {
            audio.currentTime = 0;
            if (currentTimeEl) {
                currentTimeEl.textContent = "0:00";
            }
            if (seekEl) {
                seekEl.value = "0";
            }
            return true;
        }

        if (history.length === 0) {
            if (activeTrack && activeTrack.previewUrl) {
                audio.currentTime = 0;
                return true;
            }
            return false;
        }

        var previousTrack = history.pop();
        if (activeTrack && activeTrack.previewUrl && queue.length < MAX_QUEUE_ITEMS) {
            if (!queue.some(function (q) { return isSameTrack(q, activeTrack); })) {
                queue.unshift(activeTrack);
            }
        }
        renderQueueUI();
        persistState();
        loadTrack(previousTrack, true);
        return true;
    }

    function updateMediaSession(track) {
        if (!("mediaSession" in navigator) || !track) {
            return;
        }
        try {
            if (typeof window.MediaMetadata === "function") {
                var artworkList = track.artworkUrl
                    ? [{ src: track.artworkUrl, sizes: "100x100" }]
                    : [];
                navigator.mediaSession.metadata = new window.MediaMetadata({
                    title: track.title || "Unknown Track",
                    artist: track.artist || "Unknown Artist",
                    album: track.album || "",
                    artwork: artworkList,
                });
            }
            navigator.mediaSession.setActionHandler("play", function () {
                if (activeTrack && activeTrack.previewUrl) {
                    togglePlay();
                }
            });
            navigator.mediaSession.setActionHandler("pause", function () {
                audio.pause();
            });
            navigator.mediaSession.setActionHandler("previoustrack", function () {
                playPrevious();
            });
            navigator.mediaSession.setActionHandler("nexttrack", function () {
                playNext(true);
            });
            navigator.mediaSession.setActionHandler("stop", function () {
                audio.pause();
                audio.currentTime = 0;
            });
            navigator.mediaSession.setActionHandler("seekto", function (details) {
                if (hasLoadedMetadata && details && Number.isFinite(details.seekTime)) {
                    audio.currentTime = Math.max(0, Math.min(details.seekTime, audio.duration || 30));
                }
            });
        } catch (_err) {
            /* Ignore unsupported MediaSession actions */
        }
    }

    function syncQueueNowPlaying(track, currentSec, durationSec) {
        if (!queueNowPlayingEl) {
            return;
        }
        if (!track || !track.title) {
            queueNowPlayingEl.hidden = true;
            return;
        }
        queueNowPlayingEl.hidden = false;
        if (queueNowTitleEl) {
            queueNowTitleEl.textContent = track.title;
        }
        if (queueNowArtistEl) {
            queueNowArtistEl.textContent = track.artist || "Unknown Artist";
        }
        if (queueNowArtEl) {
            queueNowArtEl.textContent = "";
            var safeQueueArt = sanitizeHttpUrl(track.artworkUrl);
            if (safeQueueArt) {
                var qImg = document.createElement("img");
                qImg.src = safeQueueArt;
                qImg.alt = "";
                qImg.loading = "lazy";
                qImg.addEventListener("error", function () {
                    queueNowArtEl.textContent = "♪";
                });
                queueNowArtEl.appendChild(qImg);
            } else {
                queueNowArtEl.textContent = "♪";
            }
        }
        if (queueNowTimeEl) {
            var cur = Number.isFinite(currentSec) && currentSec >= 0 ? currentSec : 0;
            var dur = Number.isFinite(durationSec) && durationSec > 0 ? durationSec : 30;
            queueNowTimeEl.textContent = formatTime(cur) + " / " + formatTime(dur);
        }
    }

    function applyTrackMetadataToBar(track) {
        if (titleEl) {
            titleEl.textContent = track.title;
        }
        if (artistEl) {
            artistEl.textContent = track.artist + (track.album ? " · " + track.album : "");
        }
        renderArtwork(track.artworkUrl, track.title);
        renderAttribution(track.provider, track.storeUrl);
        syncQueueNowPlaying(track, 0, 30);
    }

    function unlockAudioGesture() {
        if (gestureAudioUnlocked) {
            return;
        }
        if (activeTrack && activeTrack.previewUrl && !audio.paused && !audio.ended) {
            gestureAudioUnlocked = true;
            return;
        }
        if (activeTrack && activeTrack.previewUrl) {
            // Do not overwrite an already loaded track source; user activation remains active
            return;
        }
        var unlockTargetSelection = selectionId;
        var previousMuted = audio.muted;
        isSilentGestureUnlock = true;
        try {
            audio.muted = true;
            audio.src = SILENT_UNLOCK_WAV;
            var unlockPromise = audio.play();
            if (unlockPromise && typeof unlockPromise.then === "function") {
                unlockPromise
                    .then(function () {
                        gestureAudioUnlocked = true;
                        if (selectionId === unlockTargetSelection) {
                            audio.pause();
                            audio.removeAttribute("src");
                            audio.muted = previousMuted;
                        }
                        isSilentGestureUnlock = false;
                    })
                    .catch(function () {
                        if (selectionId === unlockTargetSelection) {
                            audio.removeAttribute("src");
                            audio.muted = previousMuted;
                        }
                        isSilentGestureUnlock = false;
                    });
            } else {
                gestureAudioUnlocked = true;
                if (selectionId === unlockTargetSelection) {
                    audio.pause();
                    audio.removeAttribute("src");
                    audio.muted = previousMuted;
                }
                isSilentGestureUnlock = false;
            }
        } catch (_unlockErr) {
            if (selectionId === unlockTargetSelection) {
                audio.muted = previousMuted;
            }
            isSilentGestureUnlock = false;
        }
    }

    function attemptPlay(capturedSelection, pausedFallbackStatus) {
        var playPromise;
        try {
            playPromise = audio.play();
        } catch (_syncErr) {
            if (capturedSelection === selectionId) {
                setStatus("Preview unavailable", true);
                updateTransportUI();
            }
            return;
        }

        if (playPromise && typeof playPromise.then === "function") {
            playPromise
                .then(function () {
                    gestureAudioUnlocked = true;
                    if (capturedSelection !== selectionId) {
                        return;
                    }
                    setStatus("Playing", false);
                    updateTransportUI();
                    persistState();
                })
                .catch(function (err) {
                    if (capturedSelection !== selectionId) {
                        return;
                    }
                    var errName = err && err.name ? err.name : "";
                    if (errName === "AbortError") {
                        if (activeTrack && activeTrack.previewUrl && audio.paused) {
                            var retryOnce = function () {
                                audio.removeEventListener("canplay", retryOnce);
                                if (capturedSelection === selectionId && activeTrack && activeTrack.previewUrl && audio.paused) {
                                    var retryPromise = audio.play();
                                    if (retryPromise && typeof retryPromise.catch === "function") {
                                        retryPromise.catch(function () {
                                            updateTransportUI();
                                        });
                                    }
                                }
                            };
                            audio.addEventListener("canplay", retryOnce);
                        }
                        updateTransportUI();
                        return;
                    }
                    if (errName === "NotAllowedError") {
                        setStatus(pausedFallbackStatus || "Press Play", false);
                        updateTransportUI();
                        persistState();
                        return;
                    }
                    setStatus("Preview unavailable", true);
                    updateTransportUI();
                });
        }
    }

    function loadTrack(rawTrack, shouldAutoplay, restoreOptions) {
        var currentSelection = ++selectionId;
        var track = normalizeTrackInput(rawTrack);
        var opts = restoreOptions || null;

        isSilentGestureUnlock = false;
        audio.pause();
        if (audio.muted && (!opts || opts.muted !== true)) {
            try {
                var savedRaw = safeGetStorageItem(STORAGE_KEY);
                var parsedSaved = savedRaw ? JSON.parse(savedRaw) : null;
                if (!parsedSaved || parsedSaved.muted !== true) {
                    audio.muted = false;
                }
            } catch (_muteErr) {
                audio.muted = false;
            }
        }
        pendingRestoreTime = null;
        pendingResumePlay = false;
        resetTimelineUI();
        resetListeningSession();
        if (checkInTrackId && (!track.id || checkInTrackId !== track.id)) {
            hideGentleCheckIn();
        }
        activeTrack = track;
        applyTrackMetadataToBar(track);

        if (opts) {
            var savedTime = Number(opts.currentTime);
            pendingRestoreTime = Number.isFinite(savedTime) && savedTime > 0 ? savedTime : null;
            pendingResumePlay = Boolean(opts.wasPlaying && track.previewUrl);
        }

        persistState();

        // Never substitute demo audio when previewUrl is missing or invalid
        if (!track.previewUrl) {
            pendingRestoreTime = null;
            pendingResumePlay = false;
            audio.removeAttribute("src");
            audio.load();
            setStatus("Preview unavailable for this track", true);
            updateTransportUI();
            return;
        }

        if (pendingRestoreTime && currentTimeEl) {
            currentTimeEl.textContent = formatTime(pendingRestoreTime);
        }

        if (audio.src !== track.previewUrl) {
            audio.src = track.previewUrl;
        } else {
            try {
                audio.currentTime = 0;
            } catch (_resetTimeErr) {
                audio.src = track.previewUrl;
            }
        }
        updateMediaSession(track);
        updateTransportUI();

        if (!shouldAutoplay) {
            if (pendingResumePlay) {
                setStatus("Resuming...", false);
            } else if (pendingRestoreTime) {
                setStatus("Paused", false);
            } else {
                setStatus("Ready", false);
            }
            return;
        }

        setStatus("Loading...", false);
        attemptPlay(currentSelection, "Press Play");
    }

    function playTrack(rawTrack) {
        var normalized = normalizeTrackInput(rawTrack);
        autoRefillPaused = false;
        advanceOnRefillArrival = false;
        lastExhaustedSignature = "";
        syncQueueRefillStatusUI();
        if (
            activeTrack &&
            activeTrack.previewUrl &&
            normalized.previewUrl &&
            activeTrack.previewUrl === normalized.previewUrl
        ) {
            if (!activeTrack.id && normalized.id) {
                activeTrack.id = normalized.id;
            }
            if (!activeTrack.genre && normalized.genre) {
                activeTrack.genre = normalized.genre;
            }
            persistState();
            var wasPausedOrEnded = audio.paused || audio.ended;
            togglePlay();
            if (wasPausedOrEnded && autoplayQueue) {
                maybeRefillQueue("seed_play");
            }
            return;
        }
        if (activeTrack && activeTrack.previewUrl) {
            pushHistory(activeTrack);
        }
        // Preserve manually pinned tracks at the front while refreshing auto-retrieved recommendations for the new seed
        if (autoplayQueue && normalized.previewUrl) {
            stripAutoQueuedTracks();
        }
        loadTrack(normalized, true);
        renderQueueUI();
        if (autoplayQueue && normalized.previewUrl) {
            maybeRefillQueue("seed_play", { supersedeInFlight: true });
        }
    }

    function applyMoodSession(options) {
        var opts = options || {};
        var combinedRaw = [];
        if (opts.autoplayTrack && typeof opts.autoplayTrack === "object") {
            combinedRaw.push(opts.autoplayTrack);
        }
        if (Array.isArray(opts.tracks)) {
            for (var tIdx = 0; tIdx < opts.tracks.length; tIdx += 1) {
                combinedRaw.push(opts.tracks[tIdx]);
            }
        }

        var playableItems = [];
        var normalizedAdded = [];
        for (var i = 0; i < combinedRaw.length; i += 1) {
            var rawItem = combinedRaw[i] || {};
            var candidate = normalizeTrackInput({
                id: rawItem.id,
                title: rawItem.title,
                artist: rawItem.artist,
                album: rawItem.album,
                genre: rawItem.genre,
                artwork_url: rawItem.artwork_url || rawItem.artworkUrl,
                preview_url: rawItem.preview_url || rawItem.previewUrl,
                source_provider: rawItem.source_provider || rawItem.provider,
                store_url: rawItem.store_url || rawItem.storeUrl,
                is_auto: true,
                reason: rawItem.reason || rawItem.explanation || "Matches your selected mood",
            });
            if (!candidate.previewUrl) {
                continue;
            }
            var alreadyIncluded = false;
            for (var dIdx = 0; dIdx < normalizedAdded.length; dIdx += 1) {
                if (isSameTrack(normalizedAdded[dIdx], candidate)) {
                    alreadyIncluded = true;
                    break;
                }
            }
            if (!alreadyIncluded) {
                normalizedAdded.push(candidate);
                playableItems.push(rawItem);
            }
        }

        // Never interrupt current playback or overwrite queue if 0 playable tracks match the mood
        if (!playableItems.length) {
            return {
                played: false,
                queuedCount: 0,
                leadTrack: null,
            };
        }

        sessionTargetMood =
            typeof opts.targetMood === "string"
                ? opts.targetMood.trim().toLowerCase().slice(0, 30)
                : "";
        sessionAvoidedMoods = Array.isArray(opts.avoidedMoods)
            ? opts.avoidedMoods
                  .filter(function (m) {
                      return typeof m === "string" && m.trim();
                  })
                  .map(function (m) {
                      return m.trim().toLowerCase().slice(0, 30);
                  })
            : [];

        autoRefillPaused = false;
        advanceOnRefillArrival = false;
        lastExhaustedSignature = "";
        ++refillRequestSeq;
        refillInFlight = false;

        var firstRaw = playableItems[0];
        var leadTrack = normalizeTrackInput({
            id: firstRaw.id,
            title: firstRaw.title,
            artist: firstRaw.artist,
            album: firstRaw.album,
            genre: firstRaw.genre,
            artwork_url: firstRaw.artwork_url || firstRaw.artworkUrl,
            preview_url: firstRaw.preview_url || firstRaw.previewUrl,
            source_provider: firstRaw.source_provider || firstRaw.provider,
            store_url: firstRaw.store_url || firstRaw.storeUrl,
            is_auto: false,
            reason: "",
        });

        if (activeTrack && activeTrack.previewUrl && !isSameTrack(activeTrack, leadTrack)) {
            pushHistory(activeTrack);
        }

        // Protect manual (+ Queue / Play Next) items at the front of Up Next
        stripAutoQueuedTracks();
        queue = queue.filter(function (existing) {
            return existing && !isSameTrack(existing, leadTrack);
        });

        loadTrack(leadTrack, true);
        var queuedCount = appendAutoRefillTracks(playableItems.slice(1));
        renderQueueUI();
        persistState();

        if (autoplayQueue && queue.length < AUTO_REFILL_THRESHOLD) {
            maybeRefillQueue("low_queue");
        }

        return {
            played: true,
            queuedCount: queuedCount,
            leadTrack: leadTrack,
        };
    }

    function triggerMoodChipPlayback(moodSlug) {
        var cleanedSlug = String(moodSlug || "").trim().toLowerCase().slice(0, 30);
        if (!cleanedSlug || !queueRefillUrl) {
            return Promise.resolve(false);
        }
        unlockAudioGesture();
        var seq = ++moodPillRequestSeq;
        var capturedSelection = selectionId;
        return fetch(queueRefillUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                Accept: "application/json",
                "X-CSRFToken": getCsrfToken(),
            },
            body: JSON.stringify({
                target_mood: cleanedSlug,
                avoided_moods: [],
                strict_mood: true,
                limit: 15,
            }),
        })
            .then(readJsonResponse)
            .then(function (res) {
                if (!res.ok || !res.body) {
                    throw new Error("HTTP " + res.status);
                }
                var data = res.body;
                if (seq !== moodPillRequestSeq || selectionId !== capturedSelection) {
                    return false;
                }
                var moodTracks = data && Array.isArray(data.tracks) ? data.tracks : [];
                if (!moodTracks.length) {
                    setStatus("No playable previews for this mood yet", false);
                    return false;
                }
                var res = applyMoodSession({
                    tracks: moodTracks,
                    targetMood: cleanedSlug,
                    avoidedMoods: [],
                });
                return Boolean(res && res.played);
            })
            .catch(function () {
                return false;
            });
    }

    function togglePlay() {
        if (!activeTrack || !activeTrack.previewUrl) {
            if (queue.length > 0) {
                playNext(false);
                return;
            }
            setStatus("Select a track first", false);
            return;
        }
        if (!audio.paused && !audio.ended) {
            audio.pause();
            return;
        }
        if (audio.ended) {
            tickActualListeningClock();
            postListeningEvent(activeTrack, "replay", actualListenedSeconds);
            resetListeningSession();
            sessionEventsSent.play_start = true;
            audio.currentTime = 0;
        }
        var currentSelection = selectionId;
        var p = audio.play();
        if (p && typeof p.catch === "function") {
            p.catch(function (err) {
                if (currentSelection !== selectionId) {
                    return;
                }
                var errName = err && err.name ? err.name : "";
                if (errName === "NotAllowedError") {
                    setStatus("Click Play again", false);
                } else if (errName !== "AbortError") {
                    setStatus("Preview unavailable", true);
                }
                updateTransportUI();
            });
        }
    }

    function replay() {
        if (!activeTrack || !activeTrack.previewUrl) {
            return;
        }
        tickActualListeningClock();
        postListeningEvent(activeTrack, "replay", actualListenedSeconds);
        resetListeningSession();
        sessionEventsSent.play_start = true;

        audio.currentTime = 0;
        if (currentTimeEl) {
            currentTimeEl.textContent = "0:00";
        }
        if (seekEl) {
            seekEl.value = "0";
        }
        if (audio.paused) {
            var p = audio.play();
            if (p && typeof p.catch === "function") {
                p.catch(function () {
                    updateTransportUI();
                });
            }
        } else {
            lastListeningTimestamp = Date.now();
            setStatus("Replaying", false);
        }
    }

    function setQueuePanelOpen(open, restoreTriggerFocus) {
        if (!queuePanelEl || !queueToggleBtn) {
            return;
        }
        var nextState = Boolean(open);
        var wasOpen = !queuePanelEl.hidden;
        var hadFocusInside = Boolean(
            document.activeElement && queuePanelEl.contains(document.activeElement)
        );
        queuePanelEl.hidden = !nextState;
        queueToggleBtn.setAttribute("aria-expanded", nextState ? "true" : "false");
        if (!nextState && wasOpen && (restoreTriggerFocus || hadFocusInside)) {
            queueToggleBtn.focus();
        }
    }

    /* Audio Element Event Listeners */
    audio.addEventListener("loadedmetadata", function () {
        if (isSilentGestureUnlock) {
            return;
        }
        var capturedSelection = selectionId;
        if (capturedSelection !== selectionId || !activeTrack || !activeTrack.previewUrl) {
            return;
        }
        if (Number.isFinite(audio.duration) && audio.duration > 0) {
            hasLoadedMetadata = true;
            if (durationEl) {
                durationEl.textContent = formatTime(audio.duration);
            }
            if (seekEl) {
                seekEl.max = String(audio.duration);
                seekEl.disabled = false;
            }
            syncQueueNowPlaying(activeTrack, audio.currentTime, audio.duration);
            if (pendingRestoreTime !== null && pendingRestoreTime > 0) {
                var safeResumeTime = Math.min(pendingRestoreTime, Math.max(0, audio.duration - 0.15));
                pendingRestoreTime = null;
                try {
                    audio.currentTime = safeResumeTime;
                } catch (_seekErr) {
                    /* Ignore transient browser seek failure */
                }
                if (currentTimeEl) {
                    currentTimeEl.textContent = formatTime(safeResumeTime);
                }
                if (seekEl) {
                    seekEl.value = String(safeResumeTime);
                }
                syncQueueNowPlaying(activeTrack, safeResumeTime, audio.duration);
            } else {
                pendingRestoreTime = null;
            }
            if (pendingResumePlay) {
                pendingResumePlay = false;
                attemptPlay(capturedSelection, "Paused — Press Play to resume");
            }
        }
    });

    audio.addEventListener("playing", function () {
        if (isSilentGestureUnlock || !activeTrack || !activeTrack.previewUrl) {
            return;
        }
        lastListeningTimestamp = Date.now();
        if (!sessionEventsSent.play_start) {
            sessionEventsSent.play_start = true;
            postListeningEvent(activeTrack, "play_start", actualListenedSeconds);
        }
        setStatus("Playing", false);
        updateTransportUI();
        persistState();
    });

    audio.addEventListener("play", function () {
        if (isSilentGestureUnlock || !activeTrack || !activeTrack.previewUrl) {
            return;
        }
        if (!audio.seeking) {
            lastListeningTimestamp = Date.now();
        }
        if (!sessionEventsSent.play_start) {
            sessionEventsSent.play_start = true;
            postListeningEvent(activeTrack, "play_start", actualListenedSeconds);
        }
        setStatus("Playing", false);
        updateTransportUI();
    });

    audio.addEventListener("seeking", function () {
        lastListeningTimestamp = null;
    });

    audio.addEventListener("seeked", function () {
        if (!audio.paused && !audio.ended) {
            lastListeningTimestamp = Date.now();
        }
        persistState();
    });

    audio.addEventListener("timeupdate", function () {
        tickActualListeningClock();
        if (hasLoadedMetadata && !isScrubbing) {
            if (currentTimeEl) {
                currentTimeEl.textContent = formatTime(audio.currentTime);
            }
            if (seekEl) {
                seekEl.value = String(audio.currentTime);
            }
            syncQueueNowPlaying(activeTrack, audio.currentTime, audio.duration);
        }
        var nowMs = Date.now();
        if (nowMs - lastTimePersistAt >= RESUME_PERSIST_THROTTLE_MS) {
            lastTimePersistAt = nowMs;
            persistState();
        }
    });

    audio.addEventListener("pause", function () {
        if (isSilentGestureUnlock) {
            return;
        }
        tickActualListeningClock();
        lastListeningTimestamp = null;
        if (!audio.ended && activeTrack && activeTrack.previewUrl) {
            setStatus("Paused", false);
        }
        updateTransportUI();
        persistState();
    });

    audio.addEventListener("ended", function () {
        if (isSilentGestureUnlock) {
            return;
        }
        tickActualListeningClock();
        lastListeningTimestamp = null;
        if (activeTrack && activeTrack.previewUrl && !sessionEventsSent.completion) {
            sessionEventsSent.completion = true;
            postListeningEvent(activeTrack, "completion", actualListenedSeconds);
        }
        if (autoplayQueue && queue.length > 0) {
            playNext(false);
            return;
        }
        if (autoplayQueue && !autoRefillPaused) {
            maybeRefillQueue("low_queue", { playFirstOnArrival: true });
        }
        setStatus("Preview finished", false);
        updateTransportUI();
        persistState();
    });

    audio.addEventListener("error", function () {
        if (isSilentGestureUnlock) {
            return;
        }
        lastListeningTimestamp = null;
        if (!activeTrack || !activeTrack.previewUrl) {
            return;
        }
        resetTimelineUI();
        setStatus("Preview unavailable", true);
        updateTransportUI();
    });

    /* Transport, Queue Panel & Volume UI Bindings */
    if (prevBtn) {
        prevBtn.addEventListener("click", function () {
            playPrevious();
        });
    }

    if (playBtn) {
        playBtn.addEventListener("click", function () {
            togglePlay();
        });
    }

    if (nextBtn) {
        nextBtn.addEventListener("click", function () {
            playNext(true);
        });
    }

    if (replayBtn) {
        replayBtn.addEventListener("click", function () {
            replay();
        });
    }

    if (queueToggleBtn && queuePanelEl) {
        queueToggleBtn.addEventListener("click", function () {
            setQueuePanelOpen(queuePanelEl.hidden);
        });
    }

    if (queueCloseBtn) {
        queueCloseBtn.addEventListener("click", function () {
            setQueuePanelOpen(false, true);
        });
    }

    if (queueClearBtn) {
        queueClearBtn.addEventListener("click", function () {
            clearQueue();
        });
    }

    if (autoplayToggleEl) {
        autoplayToggleEl.addEventListener("change", function () {
            autoplayQueue = Boolean(autoplayToggleEl.checked);
            if (autoplayQueue) {
                autoRefillPaused = false;
                lastExhaustedSignature = "";
                syncQueueRefillStatusUI();
                maybeRefillQueue("autoplay_toggled");
            } else {
                syncQueueRefillStatusUI();
            }
            persistState();
        });
    }

    if (checkinsToggleEl) {
        checkinsToggleEl.addEventListener("change", function () {
            gentleCheckInsEnabled = Boolean(checkinsToggleEl.checked);
            if (!gentleCheckInsEnabled) {
                hideGentleCheckIn();
            }
            persistState();
        });
    }

    for (var mIdx = 0; mIdx < checkinMoodBtns.length; mIdx += 1) {
        checkinMoodBtns[mIdx].addEventListener("click", function () {
            var slug = this.getAttribute("data-checkin-mood") || "";
            if (!slug) {
                return;
            }
            var pos = checkInSelectedMoods.indexOf(slug);
            if (pos !== -1) {
                checkInSelectedMoods.splice(pos, 1);
                setCheckInFeedback("", false);
            } else {
                if (checkInSelectedMoods.length >= 3) {
                    setCheckInFeedback("Select up to 3 moods per song.", true);
                    return;
                }
                checkInSelectedMoods.push(slug);
                setCheckInFeedback("", false);
            }
            syncCheckInMoodButtons();
        });
    }

    if (checkinSaveBtn) {
        checkinSaveBtn.addEventListener("click", function () {
            submitQuickFeeling();
        });
    }

    if (checkinNoteEl) {
        checkinNoteEl.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter") {
                ev.preventDefault();
                submitQuickFeeling();
            }
        });
    }

    if (checkinLaterBtn) {
        checkinLaterBtn.addEventListener("click", function () {
            if (checkInTrackId) {
                snoozedUntilByTrack[String(checkInTrackId)] = Date.now() + CHECKIN_TRACK_SNOOZE_MS;
                persistState();
            }
            hideGentleCheckIn();
        });
    }

    if (checkinDismissBtn) {
        checkinDismissBtn.addEventListener("click", function () {
            if (checkInTrackId) {
                dismissedTracks[String(checkInTrackId)] = true;
                persistState();
            }
            hideGentleCheckIn();
        });
    }

    document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
            if (queuePanelEl && !queuePanelEl.hidden) {
                setQueuePanelOpen(false, true);
            } else if (checkinCardEl && !checkinCardEl.hidden) {
                if (checkInTrackId) {
                    snoozedUntilByTrack[String(checkInTrackId)] = Date.now() + CHECKIN_TRACK_SNOOZE_MS;
                    persistState();
                }
                hideGentleCheckIn(true);
            }
        }
    });

    if (seekEl) {
        seekEl.addEventListener("input", function () {
            if (!hasLoadedMetadata) {
                return;
            }
            isScrubbing = true;
            lastListeningTimestamp = null;
            if (currentTimeEl) {
                currentTimeEl.textContent = formatTime(Number(seekEl.value));
            }
        });
        seekEl.addEventListener("change", function () {
            if (!hasLoadedMetadata) {
                isScrubbing = false;
                return;
            }
            var targetTime = Number(seekEl.value);
            if (Number.isFinite(targetTime)) {
                audio.currentTime = Math.max(0, Math.min(targetTime, audio.duration || 30));
            }
            isScrubbing = false;
            if (!audio.paused && !audio.ended) {
                lastListeningTimestamp = Date.now();
            }
        });
    }

    if (muteBtn) {
        muteBtn.addEventListener("click", function () {
            audio.muted = !audio.muted;
            updateVolumeUI();
            persistState();
        });
    }

    if (volumeEl) {
        volumeEl.addEventListener("input", function () {
            var vol = Number(volumeEl.value);
            if (Number.isFinite(vol)) {
                audio.volume = Math.max(0, Math.min(1, vol));
                if (audio.volume > 0 && audio.muted) {
                    audio.muted = false;
                }
                updateVolumeUI();
                persistState();
            }
        });
    }

    function readDatasetTrack(el) {
        return {
            id: el.getAttribute("data-track-id") || "",
            title: el.getAttribute("data-title") || "",
            artist: el.getAttribute("data-artist") || "",
            album: el.getAttribute("data-album") || "",
            genre: el.getAttribute("data-genre") || "",
            artworkUrl: el.getAttribute("data-artwork") || "",
            previewUrl: el.getAttribute("data-preview-url") || "",
            provider: el.getAttribute("data-provider") || "curator",
            storeUrl: el.getAttribute("data-store-url") || "",
        };
    }

    /* Cross-Page PJAX Navigation (Preserves <audio id="empath-audio"> & Player Chrome) */
    function isExcludedPjaxPath(pathname) {
        if (!pathname) {
            return true;
        }
        return (
            pathname.indexOf("/accounts/logout") === 0 ||
            pathname.indexOf("/accounts/login") === 0 ||
            pathname.indexOf("/accounts/signup") === 0 ||
            pathname.indexOf("/admin") === 0 ||
            pathname.indexOf("/music/api/") === 0
        );
    }

    function shouldSkipPjaxAnchor(anchor, event) {
        if (!anchor || !mainContentEl || typeof window.DOMParser !== "function") {
            return true;
        }
        if (!window.history || typeof window.history.pushState !== "function") {
            return true;
        }
        if (event.defaultPrevented || event.button !== 0) {
            return true;
        }
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return true;
        }
        if (anchor.hasAttribute("download") || anchor.hasAttribute("data-no-pjax")) {
            return true;
        }
        if (anchor.closest("#empath-player-bar")) {
            return true;
        }
        var targetAttr = (anchor.getAttribute("target") || "").trim().toLowerCase();
        if (targetAttr && targetAttr !== "_self") {
            return true;
        }
        var rawHref = (anchor.getAttribute("href") || "").trim();
        if (!rawHref || rawHref.charAt(0) === "#") {
            return true;
        }
        var parsed;
        try {
            parsed = new URL(anchor.href, window.location.href);
        } catch (_err) {
            return true;
        }
        if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
            return true;
        }
        if (parsed.origin !== window.location.origin) {
            return true;
        }
        if (isExcludedPjaxPath(parsed.pathname)) {
            return true;
        }
        if (
            parsed.pathname === window.location.pathname &&
            parsed.search === window.location.search &&
            parsed.hash
        ) {
            return true;
        }
        return false;
    }

    function updateChromeAfterSwap(fetchedDoc, finalUrl) {
        if (fetchedDoc.title) {
            document.title = fetchedDoc.title;
        }

        var nextHeadingEl = fetchedDoc.querySelector(".empath-topbar__title");
        var liveHeadingEl = document.querySelector(".empath-topbar__title");
        if (nextHeadingEl && liveHeadingEl) {
            liveHeadingEl.textContent = nextHeadingEl.textContent;
        }

        var liveSearchEl = document.getElementById("empath-global-search-input");
        var nextSearchEl = fetchedDoc.getElementById("empath-global-search-input");
        if (liveSearchEl) {
            if (nextSearchEl) {
                liveSearchEl.value = nextSearchEl.value || "";
            } else {
                try {
                    liveSearchEl.value = new URL(finalUrl).searchParams.get("q") || "";
                } catch (_err) {
                    liveSearchEl.value = "";
                }
            }
        }

        var activePaths = Object.create(null);
        var fetchedActiveLinks = fetchedDoc.querySelectorAll("#empath-sidebar .empath-nav-link.is-active");
        for (var i = 0; i < fetchedActiveLinks.length; i += 1) {
            try {
                var activeParsed = new URL(
                    fetchedActiveLinks[i].getAttribute("href") || fetchedActiveLinks[i].href,
                    window.location.origin
                );
                activePaths[activeParsed.pathname] = true;
            } catch (_err2) {
                /* Ignore malformed href */
            }
        }

        var liveNavLinks = document.querySelectorAll("#empath-sidebar .empath-nav-link");
        var hasFetchedMatches = Object.keys(activePaths).length > 0;
        var finalPathname = "";
        try {
            finalPathname = new URL(finalUrl, window.location.origin).pathname;
        } catch (_err3) {
            finalPathname = window.location.pathname;
        }

        for (var j = 0; j < liveNavLinks.length; j += 1) {
            var navLink = liveNavLinks[j];
            var linkPath = "";
            try {
                linkPath = new URL(navLink.getAttribute("href") || navLink.href, window.location.origin).pathname;
            } catch (_err4) {
                linkPath = "";
            }
            var shouldHighlight = hasFetchedMatches
                ? Boolean(activePaths[linkPath])
                : Boolean(linkPath && linkPath === finalPathname);
            navLink.classList.toggle("is-active", shouldHighlight);
        }
    }

    function scrollAfterPjaxSwap(finalUrl) {
        var hash = "";
        try {
            hash = new URL(finalUrl, window.location.href).hash || "";
        } catch (_err) {
            hash = "";
        }
        if (hash && hash.length > 1) {
            var targetEl = document.getElementById(hash.slice(1));
            if (targetEl && typeof targetEl.scrollIntoView === "function") {
                targetEl.scrollIntoView();
                return;
            }
        }
        if (mainContentEl) {
            mainContentEl.scrollTop = 0;
        }
        window.scrollTo(0, 0);
    }

    function applyPjaxDocumentSwap(htmlText, finalUrl, pushHistory, opts) {
        var options = opts || {};
        var parser = new window.DOMParser();
        var fetchedDoc = parser.parseFromString(htmlText, "text/html");
        var nextMain = fetchedDoc ? fetchedDoc.getElementById("empath-main") : null;
        if (!nextMain) {
            return false;
        }

        mainContentEl.innerHTML = nextMain.innerHTML;
        mainContentEl.classList.remove("is-pjax-entered");
        void mainContentEl.offsetWidth;
        mainContentEl.classList.add("is-pjax-entered");
        updateChromeAfterSwap(fetchedDoc, finalUrl);

        var swappedParsed = new URL(finalUrl, window.location.href);
        currentPjaxPathKey = swappedParsed.pathname + swappedParsed.search;
        if (pushHistory && finalUrl !== window.location.href) {
            window.history.pushState(
                { empathPjax: true, url: finalUrl },
                "",
                finalUrl
            );
        }

        scrollAfterPjaxSwap(finalUrl);
        syncTriggerHighlights();
        var pageLoadedDetail = {
            url: finalUrl,
            isPopState: Boolean(options.isPopState),
        };
        document.dispatchEvent(
            new window.CustomEvent("empathtune:page-loaded", {
                detail: pageLoadedDetail,
            })
        );
        document.dispatchEvent(
            new window.CustomEvent("empath:page-loaded", {
                detail: pageLoadedDetail,
            })
        );
        return true;
    }

    function isPjaxPostForm(form, actionUrl) {
        if (!form || !actionUrl) {
            return false;
        }
        if (form.hasAttribute("data-pjax-form")) {
            return true;
        }
        var pathname = actionUrl.pathname || "";
        return (
            pathname.indexOf("/music/track/") === 0 ||
            pathname.indexOf("/music/feeling/") === 0
        );
    }

    function pjaxSubmitForm(form, actionUrl, submitter) {
        if (!mainContentEl || typeof window.DOMParser !== "function") {
            return false;
        }
        if (form.getAttribute("data-pjax-submitting") === "1") {
            return true;
        }

        form.setAttribute("data-pjax-submitting", "1");
        var submitButtons = [];
        var candidates = form.querySelectorAll('button[type="submit"], input[type="submit"], button:not([type])');
        for (var bIdx = 0; bIdx < candidates.length; bIdx += 1) {
            if (!candidates[bIdx].disabled) {
                candidates[bIdx].disabled = true;
                submitButtons.push(candidates[bIdx]);
            }
        }

        function unlockForm() {
            form.removeAttribute("data-pjax-submitting");
            for (var i = 0; i < submitButtons.length; i += 1) {
                submitButtons[i].disabled = false;
            }
        }

        var formData = new FormData(form);
        if (submitter && submitter.name) {
            formData.append(submitter.name, submitter.value || "");
        }

        var seq = ++pjaxRequestSeq;
        if (pjaxAbortController) {
            pjaxAbortController.abort();
            pjaxAbortController = null;
        }

        mainContentEl.setAttribute("aria-busy", "true");
        mainContentEl.classList.add("is-pjax-loading");

        fetch(actionUrl.href, {
            method: "POST",
            body: formData,
            credentials: "same-origin",
            redirect: "follow",
            headers: {
                "X-Requested-With": "EmpathTune-PJAX",
                Accept: "text/html,application/xhtml+xml",
            },
        })
            .then(function (resp) {
                var finalUrl = resp.url || actionUrl.href;
                var finalParsed;
                try {
                    finalParsed = new URL(finalUrl, window.location.href);
                } catch (_err) {
                    finalParsed = actionUrl;
                }
                if (finalParsed.origin !== window.location.origin || isExcludedPjaxPath(finalParsed.pathname)) {
                    persistState();
                    window.location.assign(finalUrl);
                    return null;
                }
                var contentType = (resp.headers.get("Content-Type") || "").toLowerCase();
                if (contentType && contentType.indexOf("text/html") === -1) {
                    return { fallbackToNative: true, finalUrl: finalUrl, redirected: Boolean(resp.redirected) };
                }
                return resp.text().then(function (htmlText) {
                    return {
                        fallbackToNative: false,
                        htmlText: htmlText,
                        finalUrl: finalUrl,
                        redirected: Boolean(resp.redirected),
                    };
                });
            })
            .then(function (result) {
                if (!result || seq !== pjaxRequestSeq) {
                    return false;
                }
                if (result.fallbackToNative) {
                    persistState();
                    if (result.redirected) {
                        window.location.assign(result.finalUrl);
                    } else {
                        unlockForm();
                        window.HTMLFormElement.prototype.submit.call(form);
                    }
                    return false;
                }
                var swapped = applyPjaxDocumentSwap(result.htmlText, result.finalUrl, true, {
                    isPopState: false,
                });
                if (!swapped) {
                    persistState();
                    window.location.assign(result.finalUrl);
                    return false;
                }
                return true;
            })
            .catch(function (err) {
                if (err && err.name === "AbortError") {
                    return false;
                }
                unlockForm();
                persistState();
                window.HTMLFormElement.prototype.submit.call(form);
                return false;
            })
            .finally(function () {
                unlockForm();
                if (seq === pjaxRequestSeq && mainContentEl) {
                    mainContentEl.removeAttribute("aria-busy");
                    mainContentEl.classList.remove("is-pjax-loading");
                }
            });

        return true;
    }

    function pjaxNavigate(rawUrl, options) {
        var opts = options || {};
        var pushHistory = opts.pushState !== false;

        var parsedTarget;
        try {
            parsedTarget = new URL(rawUrl, window.location.href);
        } catch (_err) {
            window.location.assign(rawUrl);
            return Promise.resolve(false);
        }

        if (
            !mainContentEl ||
            typeof window.DOMParser !== "function" ||
            parsedTarget.origin !== window.location.origin ||
            isExcludedPjaxPath(parsedTarget.pathname)
        ) {
            window.location.assign(parsedTarget.href);
            return Promise.resolve(false);
        }

        var seq = ++pjaxRequestSeq;
        if (pjaxAbortController) {
            pjaxAbortController.abort();
        }
        if (typeof window.AbortController === "function") {
            pjaxAbortController = new window.AbortController();
        }

        mainContentEl.setAttribute("aria-busy", "true");
        mainContentEl.classList.add("is-pjax-loading");

        var fetchOpts = {
            method: "GET",
            credentials: "same-origin",
            headers: {
                "X-Requested-With": "EmpathTune-PJAX",
                Accept: "text/html,application/xhtml+xml",
            },
        };
        if (pjaxAbortController) {
            fetchOpts.signal = pjaxAbortController.signal;
        }

        return fetch(parsedTarget.href, fetchOpts)
            .then(function (resp) {
                var finalUrl = resp.url || parsedTarget.href;
                var finalParsed;
                try {
                    finalParsed = new URL(finalUrl, window.location.href);
                } catch (_err) {
                    finalParsed = parsedTarget;
                }
                if (finalParsed.origin !== window.location.origin || isExcludedPjaxPath(finalParsed.pathname)) {
                    window.location.assign(finalUrl);
                    return null;
                }
                var contentType = (resp.headers.get("Content-Type") || "").toLowerCase();
                if (contentType && contentType.indexOf("text/html") === -1) {
                    window.location.assign(finalUrl);
                    return null;
                }
                return resp.text().then(function (htmlText) {
                    return {
                        htmlText: htmlText,
                        finalUrl:
                            !finalParsed.hash && parsedTarget.hash && finalParsed.pathname === parsedTarget.pathname
                                ? finalParsed.href + parsedTarget.hash
                                : finalUrl,
                    };
                });
            })
            .then(function (result) {
                if (!result || seq !== pjaxRequestSeq) {
                    return false;
                }
                var swapped = applyPjaxDocumentSwap(result.htmlText, result.finalUrl, pushHistory, opts);
                if (!swapped) {
                    window.location.assign(result.finalUrl);
                    return false;
                }
                return true;
            })
            .catch(function (err) {
                if (err && err.name === "AbortError") {
                    return false;
                }
                window.location.assign(parsedTarget.href);
                return false;
            })
            .finally(function () {
                if (seq === pjaxRequestSeq && mainContentEl) {
                    mainContentEl.removeAttribute("aria-busy");
                    mainContentEl.classList.remove("is-pjax-loading");
                }
            });
    }

    window.addEventListener("popstate", function () {
        if (!mainContentEl) {
            return;
        }
        var nextPathKey = window.location.pathname + window.location.search;
        if (nextPathKey === currentPjaxPathKey) {
            return;
        }
        currentPjaxPathKey = nextPathKey;
        pjaxNavigate(window.location.href, { pushState: false, isPopState: true });
    });

    window.addEventListener("pagehide", function () {
        if (!isLoggingOut) {
            persistState();
        }
    });

    function isLogoutForm(form) {
        if (!form || form.tagName !== "FORM") {
            return false;
        }
        if (form.hasAttribute("data-empath-logout-form")) {
            return true;
        }
        var rawAction = (form.getAttribute("action") || "").trim();
        if (!rawAction) {
            return false;
        }
        try {
            var parsedAction = new URL(rawAction, window.location.href);
            return /\/logout\/?$/i.test(parsedAction.pathname);
        } catch (_err) {
            return rawAction.indexOf("/logout") !== -1;
        }
    }

    document.addEventListener("submit", function (event) {
        var rawTarget = event.target;
        if (rawTarget && isLogoutForm(rawTarget)) {
            handleLogoutReset();
            return;
        }
        if (event.defaultPrevented) {
            return;
        }
        var form = rawTarget;
        if (!form || form.tagName !== "FORM" || !mainContentEl) {
            return;
        }
        if (
            form.hasAttribute("data-no-pjax") ||
            form.hasAttribute("data-mood-chat-form") ||
            form.id === "live-search-form" ||
            form.closest("[data-mood-chat-widget]")
        ) {
            return;
        }
        var method = (form.getAttribute("method") || "get").trim().toLowerCase();
        var actionRaw = form.getAttribute("action") || window.location.href;
        var actionUrl;
        try {
            actionUrl = new URL(actionRaw, window.location.href);
        } catch (_err) {
            return;
        }
        if (actionUrl.origin !== window.location.origin || isExcludedPjaxPath(actionUrl.pathname)) {
            return;
        }
        if (method === "post") {
            if (!isPjaxPostForm(form, actionUrl)) {
                return;
            }
            event.preventDefault();
            pjaxSubmitForm(form, actionUrl, event.submitter || null);
            return;
        }
        if (method !== "get") {
            return;
        }
        event.preventDefault();
        var formParams = new URLSearchParams(new FormData(form));
        actionUrl.search = formParams.toString();
        pjaxNavigate(actionUrl.href, { pushState: true });
    });

    /* Delegated [data-play-track], [data-queue-track], Favorite & Same-Origin PJAX Click Handlers */
    document.addEventListener("click", function (event) {
        var playTrigger = event.target.closest("[data-play-track]");
        if (playTrigger && !playTrigger.disabled) {
            event.preventDefault();
            playTrack(readDatasetTrack(playTrigger));
            return;
        }

        var queueTrigger = event.target.closest("[data-queue-track]");
        if (queueTrigger && !queueTrigger.disabled) {
            event.preventDefault();
            var playNextOpt = queueTrigger.getAttribute("data-queue-next") === "1";
            enqueueTrack(readDatasetTrack(queueTrigger), { next: playNextOpt });
            return;
        }

        var favTrigger = event.target.closest("[data-toggle-favorite]");
        if (favTrigger && !favTrigger.disabled) {
            event.preventDefault();
            var favUrl = favTrigger.getAttribute("data-favorite-url") || "";
            var favTrackId = favTrigger.getAttribute("data-track-id") || "";
            if (!favUrl) {
                return;
            }
            favTrigger.disabled = true;
            fetch(favUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    Accept: "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
            })
                .then(readJsonResponse)
                .then(function (res) {
                    if (!res.ok || !res.body) {
                        throw new Error("HTTP " + res.status);
                    }
                    var data = res.body;
                    var isFav = Boolean(data && data.is_favorite);
                    var selector = favTrackId
                        ? '[data-toggle-favorite][data-track-id="' + favTrackId + '"]'
                        : null;
                    var buttons = selector ? document.querySelectorAll(selector) : [favTrigger];
                    for (var i = 0; i < buttons.length; i += 1) {
                        buttons[i].classList.toggle("is-favorite", isFav);
                        buttons[i].setAttribute("aria-pressed", isFav ? "true" : "false");
                        if (buttons[i].classList.contains("empath-fav-toggle")) {
                            buttons[i].textContent = isFav ? "♥" : "♡";
                        } else {
                            buttons[i].textContent = isFav ? "★ Favorited" : "☆ Favorite";
                        }
                    }
                    if (favTrackId) {
                        var badges = document.querySelectorAll(
                            '[data-favorite-badge="' + favTrackId + '"]'
                        );
                        for (var bIdx = 0; bIdx < badges.length; bIdx += 1) {
                            badges[bIdx].hidden = !isFav;
                        }
                    }
                    if (data && typeof data.favorites_count === "number") {
                        var totals = document.querySelectorAll("[data-favorites-total]");
                        for (var tIdx = 0; tIdx < totals.length; tIdx += 1) {
                            totals[tIdx].textContent = String(data.favorites_count);
                        }
                    }
                })
                .catch(function () {
                    setStatus("Could not update favorite status", true);
                })
                .finally(function () {
                    favTrigger.disabled = false;
                });
            return;
        }

        var curatorFilterBtn = event.target.closest("[data-curator-filter]");
        if (curatorFilterBtn) {
            event.preventDefault();
            var filterMode = curatorFilterBtn.getAttribute("data-curator-filter") || "all";
            var allCuratorBtns = document.querySelectorAll("[data-curator-filter]");
            for (var cIdx = 0; cIdx < allCuratorBtns.length; cIdx += 1) {
                allCuratorBtns[cIdx].classList.toggle("is-active", allCuratorBtns[cIdx] === curatorFilterBtn);
            }
            var curatorRows = document.querySelectorAll("[data-curator-row]");
            for (var rIdx = 0; rIdx < curatorRows.length; rIdx += 1) {
                var rowState = curatorRows[rIdx].getAttribute("data-preview-state") || "missing";
                curatorRows[rIdx].hidden = filterMode !== "all" && rowState !== filterMode;
            }
            return;
        }

        var navAnchor = event.target.closest("a[href]");
        if (navAnchor && !shouldSkipPjaxAnchor(navAnchor, event)) {
            var moodChipSlug = "";
            var isMoodResetLink = false;
            if (navAnchor.classList.contains("empath-pill")) {
                try {
                    var pillUrl = new URL(navAnchor.href, window.location.href);
                    if (pillUrl.pathname.indexOf("/music/discover") === 0) {
                        moodChipSlug = (pillUrl.searchParams.get("mood") || "").trim().toLowerCase();
                        if (!moodChipSlug && !pillUrl.searchParams.get("q")) {
                            isMoodResetLink = true;
                        }
                    }
                } catch (_pillErr) {
                    moodChipSlug = "";
                }
            }
            event.preventDefault();
            if (isMoodResetLink) {
                sessionTargetMood = "";
                sessionAvoidedMoods = [];
                persistState();
            }
            pjaxNavigate(navAnchor.href, { pushState: true });
            if (moodChipSlug) {
                triggerMoodChipPlayback(moodChipSlug);
            }
        }
    });

    /* Restore Session State Scoped Strictly to the Authenticated User */
    (function restoreSessionState() {
        try {
            activeUserId = resolveActiveUserId();
            STORAGE_KEY = STATE_STORAGE_PREFIX + activeUserId;
            QUEUE_STORAGE_KEY = QUEUE_STORAGE_PREFIX + activeUserId;

            var storedOwnerId = safeGetStorageItem(ACTIVE_USER_STORAGE_KEY);
            if (activeUserId === "anon" || storedOwnerId !== activeUserId) {
                purgePlayerSessionStorage();
                resetPlayerToEmptyState();
                safeSetStorageItem(ACTIVE_USER_STORAGE_KEY, activeUserId);
                return;
            }

            safeSetStorageItem(ACTIVE_USER_STORAGE_KEY, activeUserId);
            var raw = safeGetStorageItem(STORAGE_KEY);
            var rawQueue = safeGetStorageItem(QUEUE_STORAGE_KEY);
            if (!raw && !rawQueue) {
                updateVolumeUI();
                renderQueueUI();
                updateTransportUI();
                return;
            }
            var saved = raw ? JSON.parse(raw) : {};
            if (saved && saved.userId && String(saved.userId) !== activeUserId) {
                purgePlayerSessionStorage();
                resetPlayerToEmptyState();
                safeSetStorageItem(ACTIVE_USER_STORAGE_KEY, activeUserId);
                return;
            }
            if (saved && typeof saved.volume === "number" && Number.isFinite(saved.volume)) {
                audio.volume = Math.max(0, Math.min(1, saved.volume));
            }
            if (saved && typeof saved.muted === "boolean") {
                audio.muted = saved.muted;
            }
            if (saved && typeof saved.autoplayQueue === "boolean") {
                autoplayQueue = saved.autoplayQueue;
            }
            if (saved && typeof saved.autoRefillPaused === "boolean") {
                autoRefillPaused = saved.autoRefillPaused;
            }
            if (saved && typeof saved.sessionTargetMood === "string") {
                sessionTargetMood = saved.sessionTargetMood.trim().toLowerCase().slice(0, 30);
            }
            if (saved && Array.isArray(saved.sessionAvoidedMoods)) {
                sessionAvoidedMoods = saved.sessionAvoidedMoods
                    .filter(function (m) {
                        return typeof m === "string" && m.trim();
                    })
                    .map(function (m) {
                        return m.trim().toLowerCase().slice(0, 30);
                    })
                    .slice(0, 6);
            }
            if (saved && typeof saved.gentleCheckInsEnabled === "boolean") {
                gentleCheckInsEnabled = saved.gentleCheckInsEnabled;
            }
            if (saved && typeof saved.lastCheckInPromptAt === "number" && Number.isFinite(saved.lastCheckInPromptAt)) {
                lastCheckInPromptAt = Math.max(0, saved.lastCheckInPromptAt);
            }
            if (saved && saved.snoozedUntilByTrack && typeof saved.snoozedUntilByTrack === "object") {
                snoozedUntilByTrack = saved.snoozedUntilByTrack;
            }
            if (saved && saved.answeredTracks && typeof saved.answeredTracks === "object") {
                answeredTracks = saved.answeredTracks;
            }
            if (saved && saved.dismissedTracks && typeof saved.dismissedTracks === "object") {
                dismissedTracks = saved.dismissedTracks;
            }
            var parsedQueueSource = null;
            if (rawQueue) {
                try {
                    var candidateQueue = JSON.parse(rawQueue);
                    if (Array.isArray(candidateQueue)) {
                        parsedQueueSource = candidateQueue;
                    }
                } catch (_qErr) {
                    parsedQueueSource = null;
                }
            }
            if (!parsedQueueSource && saved && Array.isArray(saved.queue)) {
                parsedQueueSource = saved.queue;
            }
            if (Array.isArray(parsedQueueSource)) {
                queue = parsedQueueSource
                    .map(normalizeTrackInput)
                    .filter(function (t) { return Boolean(t.previewUrl); })
                    .slice(0, MAX_QUEUE_ITEMS);
            }
            if (saved && Array.isArray(saved.history)) {
                history = saved.history
                    .map(normalizeTrackInput)
                    .filter(function (t) { return Boolean(t.previewUrl); })
                    .slice(0, MAX_HISTORY_ITEMS);
            }
            updateVolumeUI();
            renderQueueUI();

            if (saved && saved.track && saved.track.title) {
                var savedResumeTime =
                    typeof saved.currentTime === "number" && Number.isFinite(saved.currentTime)
                        ? Math.max(0, saved.currentTime)
                        : 0;
                var wasPlayingSaved = Boolean(saved.wasPlaying && saved.track.previewUrl);
                loadTrack(saved.track, false, {
                    currentTime: savedResumeTime,
                    wasPlaying: wasPlayingSaved,
                });
            } else {
                updateTransportUI();
            }
        } catch (_err) {
            updateVolumeUI();
            renderQueueUI();
        }
    })();

    window.EmpathPlayer = {
        playTrack: playTrack,
        togglePlay: togglePlay,
        replay: replay,
        enqueueTrack: enqueueTrack,
        removeFromQueue: removeFromQueue,
        moveQueueItem: moveQueueItem,
        clearQueue: clearQueue,
        playNext: function () { return playNext(true); },
        playPrevious: playPrevious,
        refillQueue: function () { return maybeRefillQueue("autoplay_toggled"); },
        applyMoodSession: applyMoodSession,
        unlockAudioGesture: unlockAudioGesture,
        syncHighlights: syncTriggerHighlights,
        navigate: function (url) { return pjaxNavigate(url, { pushState: true }); },
        resetForLogout: handleLogoutReset,
        getState: function () {
            return {
                userId: activeUserId,
                storageKey: STORAGE_KEY,
                queueStorageKey: QUEUE_STORAGE_KEY,
                selectionId: selectionId,
                hasLoadedMetadata: hasLoadedMetadata,
                track: activeTrack,
                activeTrack: activeTrack,
                currentTime: Number.isFinite(audio.currentTime) ? audio.currentTime : 0,
                wasPlaying: Boolean(activeTrack && activeTrack.previewUrl && !audio.paused && !audio.ended),
                queue: queue.slice(),
                autoplayQueue: autoplayQueue,
                autoRefillPaused: autoRefillPaused,
                refillInFlight: refillInFlight,
                sessionTargetMood: sessionTargetMood,
                sessionAvoidedMoods: sessionAvoidedMoods.slice(),
                gentleCheckInsEnabled: gentleCheckInsEnabled,
                actualListenedSeconds: actualListenedSeconds,
            };
        },
    };
})();
