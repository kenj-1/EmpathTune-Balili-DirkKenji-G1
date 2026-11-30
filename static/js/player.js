/* EmpathTune Coordinated Audio Controller, User-Managed Queue & Listening Tracker */
(function () {
    "use strict";

    var STORAGE_KEY = "empathtune_player_state_v2";
    var LEGACY_STORAGE_KEY = "empathtune_player_state_v1";
    var ITUNES_ATTRIBUTION = "Preview provided by Apple Music / iTunes";
    var MAX_QUEUE_ITEMS = 50;
    var MAX_HISTORY_ITEMS = 25;

    var audio = document.getElementById("empath-audio");
    var playerBar = document.getElementById("empath-player-bar");
    if (!audio || !playerBar) {
        return;
    }

    var eventsUrl = playerBar.getAttribute("data-events-url") || "/music/api/listening-events/";
    var barCsrfToken = playerBar.getAttribute("data-csrf-token") || "";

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
    var queueClearBtn = document.getElementById("empath-queue-clear-btn");
    var queueCloseBtn = document.getElementById("empath-queue-close-btn");
    var autoplayToggleEl = document.getElementById("empath-autoplay-toggle");

    var muteBtn = document.getElementById("empath-mute-btn");
    var volumeEl = document.getElementById("empath-volume");
    var volumeValueEl = document.getElementById("empath-volume-value");

    var selectionId = 0;
    var hasLoadedMetadata = false;
    var isScrubbing = false;
    var activeTrack = null;
    var queue = [];
    var history = [];
    var autoplayQueue = true;

    /* Actual-Listening Clock & Session Event Flags */
    var actualListenedSeconds = 0;
    var lastListeningTimestamp = null;
    var sessionEventsSent = {
        play_start: false,
        meaningful_listen: false,
        completion: false,
        early_skip: false,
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
        sessionEventsSent = {
            play_start: false,
            meaningful_listen: false,
            completion: false,
            early_skip: false,
        };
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
            }).catch(function () {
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

        if (playBtn) {
            playBtn.disabled = !hasPlayableTrack;
            playBtn.textContent = isPlaying ? "❚❚" : "▶";
            playBtn.setAttribute("aria-label", isPlaying ? "Pause preview" : "Play preview");
        }
        if (replayBtn) {
            replayBtn.disabled = !hasPlayableTrack;
        }
        if (nextBtn) {
            nextBtn.disabled = queue.length === 0;
        }
        if (prevBtn) {
            prevBtn.disabled = history.length === 0 && !hasPlayableTrack;
        }
        syncTriggerHighlights();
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
            durationEl.textContent = "--:--";
        }
        if (seekEl) {
            seekEl.value = "0";
            seekEl.max = "30";
            seekEl.disabled = true;
        }
    }

    function renderQueueUI() {
        if (queueCountEl) {
            queueCountEl.textContent = String(queue.length);
        }
        if (queueSummaryEl) {
            queueSummaryEl.textContent = queue.length + " queued";
        }
        if (queueClearBtn) {
            queueClearBtn.disabled = queue.length === 0;
        }
        if (autoplayToggleEl) {
            autoplayToggleEl.checked = autoplayQueue;
        }
        if (!queueListEl) {
            updateTransportUI();
            return;
        }

        queueListEl.textContent = "";
        if (queue.length === 0) {
            var emptyDiv = document.createElement("div");
            emptyDiv.className = "empath-queue-empty";
            emptyDiv.textContent =
                'Your Up Next queue is empty. Click "+ Queue" or "Play Next" on any playable track to line up previews.';
            queueListEl.appendChild(emptyDiv);
            updateTransportUI();
            return;
        }

        queue.forEach(function (item, idx) {
            var row = document.createElement("div");
            row.className = "empath-queue-item";

            var mainBtn = document.createElement("button");
            mainBtn.type = "button";
            mainBtn.className = "empath-queue-item__main";
            mainBtn.setAttribute("aria-label", "Play queued track " + item.title);
            mainBtn.addEventListener("click", function () {
                var selected = queue.splice(idx, 1)[0];
                if (activeTrack && activeTrack.previewUrl) {
                    pushHistory(activeTrack);
                }
                renderQueueUI();
                persistState();
                loadTrack(selected, true);
            });

            var indexSpan = document.createElement("span");
            indexSpan.className = "empath-queue-item__index";
            indexSpan.textContent = String(idx + 1) + ".";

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
            mainBtn.appendChild(indexSpan);
            mainBtn.appendChild(textWrap);

            var actionsWrap = document.createElement("div");
            actionsWrap.className = "empath-queue-item__actions";

            var upBtn = document.createElement("button");
            upBtn.type = "button";
            upBtn.className = "empath-queue-mini-btn";
            upBtn.textContent = "↑";
            upBtn.disabled = idx === 0;
            upBtn.setAttribute("aria-label", "Move up");
            upBtn.addEventListener("click", function () {
                moveQueueItem(idx, -1);
            });

            var downBtn = document.createElement("button");
            downBtn.type = "button";
            downBtn.className = "empath-queue-mini-btn";
            downBtn.textContent = "↓";
            downBtn.disabled = idx === queue.length - 1;
            downBtn.setAttribute("aria-label", "Move down");
            downBtn.addEventListener("click", function () {
                moveQueueItem(idx, 1);
            });

            var removeBtn = document.createElement("button");
            removeBtn.type = "button";
            removeBtn.className = "empath-queue-mini-btn";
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

        updateTransportUI();
    }

    function persistState() {
        try {
            var payload = {
                track: activeTrack,
                queue: queue.slice(0, MAX_QUEUE_ITEMS),
                history: history.slice(0, MAX_HISTORY_ITEMS),
                autoplayQueue: autoplayQueue,
                volume: audio.volume,
                muted: audio.muted,
            };
            window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
        } catch (_err) {
            /* sessionStorage unavailable or quota exceeded */
        }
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
        var provider = String(item.provider || item.source_provider || "curator").trim().toLowerCase();
        var artworkUrl = sanitizeHttpUrl(item.artworkUrl || item.artwork_url || "");
        var storeUrl = sanitizeHttpUrl(item.storeUrl || item.store_url || "");
        var previewUrl = sanitizeHttpUrl(item.previewUrl || item.preview_url || "");

        // Respect Apple Music / iTunes capability rule: require store_url when provider is itunes
        if (provider === "itunes" && !storeUrl) {
            previewUrl = "";
        }

        return {
            id: id,
            title: title,
            artist: artist,
            album: album,
            artworkUrl: artworkUrl,
            previewUrl: previewUrl,
            provider: provider,
            storeUrl: storeUrl,
        };
    }

    function enqueueTrack(rawTrack, options) {
        var opts = options || {};
        var playNextFlag = Boolean(opts.next);
        var track = normalizeTrackInput(rawTrack);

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
            if (playNextFlag && existingIdx !== 0) {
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
            if (playNextFlag) {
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
            queue.push(track);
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
        queue.splice(index, 1);
        renderQueueUI();
        persistState();
    }

    function moveQueueItem(index, offset) {
        var targetIndex = index + offset;
        if (index < 0 || index >= queue.length || targetIndex < 0 || targetIndex >= queue.length) {
            return;
        }
        var moved = queue.splice(index, 1)[0];
        queue.splice(targetIndex, 0, moved);
        renderQueueUI();
        persistState();
    }

    function clearQueue() {
        queue = [];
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

    function applyTrackMetadataToBar(track) {
        if (titleEl) {
            titleEl.textContent = track.title;
        }
        if (artistEl) {
            artistEl.textContent = track.artist + (track.album ? " · " + track.album : "");
        }
        renderArtwork(track.artworkUrl, track.title);
        renderAttribution(track.provider, track.storeUrl);
    }

    function loadTrack(rawTrack, shouldAutoplay) {
        var currentSelection = ++selectionId;
        var track = normalizeTrackInput(rawTrack);

        audio.pause();
        resetTimelineUI();
        resetListeningSession();
        activeTrack = track;
        applyTrackMetadataToBar(track);
        persistState();

        // Never substitute demo audio when previewUrl is missing or invalid
        if (!track.previewUrl) {
            audio.removeAttribute("src");
            audio.load();
            setStatus("Preview unavailable for this track", true);
            updateTransportUI();
            return;
        }

        audio.src = track.previewUrl;
        audio.load();
        updateMediaSession(track);
        updateTransportUI();

        if (!shouldAutoplay) {
            setStatus("Ready", false);
            return;
        }

        setStatus("Loading...", false);
        var playPromise;
        try {
            playPromise = audio.play();
        } catch (_syncErr) {
            if (currentSelection === selectionId) {
                setStatus("Preview unavailable", true);
                updateTransportUI();
            }
            return;
        }

        if (playPromise && typeof playPromise.then === "function") {
            playPromise
                .then(function () {
                    if (currentSelection !== selectionId) {
                        return;
                    }
                    setStatus("Playing", false);
                    updateTransportUI();
                })
                .catch(function (err) {
                    if (currentSelection !== selectionId) {
                        return;
                    }
                    var errName = err && err.name ? err.name : "";
                    if (errName === "AbortError") {
                        updateTransportUI();
                        return;
                    }
                    if (errName === "NotAllowedError") {
                        setStatus("Press Play", false);
                        updateTransportUI();
                        return;
                    }
                    setStatus("Preview unavailable", true);
                    updateTransportUI();
                });
        }
    }

    function playTrack(rawTrack) {
        var normalized = normalizeTrackInput(rawTrack);
        if (
            activeTrack &&
            activeTrack.previewUrl &&
            normalized.previewUrl &&
            activeTrack.previewUrl === normalized.previewUrl
        ) {
            if (!activeTrack.id && normalized.id) {
                activeTrack.id = normalized.id;
                persistState();
            }
            togglePlay();
            return;
        }
        if (activeTrack && activeTrack.previewUrl) {
            pushHistory(activeTrack);
        }
        loadTrack(normalized, true);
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

    function setQueuePanelOpen(open) {
        if (!queuePanelEl || !queueToggleBtn) {
            return;
        }
        var nextState = Boolean(open);
        queuePanelEl.hidden = !nextState;
        queueToggleBtn.setAttribute("aria-expanded", nextState ? "true" : "false");
    }

    /* Audio Element Event Listeners */
    audio.addEventListener("loadedmetadata", function () {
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
        }
    });

    audio.addEventListener("playing", function () {
        if (!activeTrack || !activeTrack.previewUrl) {
            return;
        }
        lastListeningTimestamp = Date.now();
        if (!sessionEventsSent.play_start) {
            sessionEventsSent.play_start = true;
            postListeningEvent(activeTrack, "play_start", actualListenedSeconds);
        }
        setStatus("Playing", false);
        updateTransportUI();
    });

    audio.addEventListener("play", function () {
        if (!audio.seeking) {
            lastListeningTimestamp = Date.now();
        }
        if (activeTrack && activeTrack.previewUrl && !sessionEventsSent.play_start) {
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
    });

    audio.addEventListener("timeupdate", function () {
        tickActualListeningClock();
        if (!hasLoadedMetadata || isScrubbing) {
            return;
        }
        if (currentTimeEl) {
            currentTimeEl.textContent = formatTime(audio.currentTime);
        }
        if (seekEl) {
            seekEl.value = String(audio.currentTime);
        }
    });

    audio.addEventListener("pause", function () {
        tickActualListeningClock();
        lastListeningTimestamp = null;
        if (!audio.ended && activeTrack && activeTrack.previewUrl) {
            setStatus("Paused", false);
        }
        updateTransportUI();
    });

    audio.addEventListener("ended", function () {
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
        setStatus("Preview finished", false);
        updateTransportUI();
    });

    audio.addEventListener("error", function () {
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
            setQueuePanelOpen(false);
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
            persistState();
        });
    }

    document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && queuePanelEl && !queuePanelEl.hidden) {
            setQueuePanelOpen(false);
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
            artworkUrl: el.getAttribute("data-artwork") || "",
            previewUrl: el.getAttribute("data-preview-url") || "",
            provider: el.getAttribute("data-provider") || "curator",
            storeUrl: el.getAttribute("data-store-url") || "",
        };
    }

    /* Delegated [data-play-track] & [data-queue-track] Click Handlers */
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
        }
    });

    /* Restore Session State Across Server-Rendered Page Navigations */
    (function restoreSessionState() {
        try {
            var raw =
                window.sessionStorage.getItem(STORAGE_KEY) ||
                window.sessionStorage.getItem(LEGACY_STORAGE_KEY);
            if (!raw) {
                updateVolumeUI();
                renderQueueUI();
                return;
            }
            var saved = JSON.parse(raw);
            if (saved && typeof saved.volume === "number" && Number.isFinite(saved.volume)) {
                audio.volume = Math.max(0, Math.min(1, saved.volume));
            }
            if (saved && typeof saved.muted === "boolean") {
                audio.muted = saved.muted;
            }
            if (saved && typeof saved.autoplayQueue === "boolean") {
                autoplayQueue = saved.autoplayQueue;
            }
            if (saved && Array.isArray(saved.queue)) {
                queue = saved.queue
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
                loadTrack(saved.track, false);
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
        syncHighlights: syncTriggerHighlights,
        getState: function () {
            return {
                selectionId: selectionId,
                hasLoadedMetadata: hasLoadedMetadata,
                track: activeTrack,
                queue: queue.slice(),
                autoplayQueue: autoplayQueue,
                actualListenedSeconds: actualListenedSeconds,
            };
        },
    };
})();
