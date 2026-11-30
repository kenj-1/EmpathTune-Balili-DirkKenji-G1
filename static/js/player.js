/* EmpathTune Single Coordinated Browser Audio Controller */
(function () {
    "use strict";

    var STORAGE_KEY = "empathtune_player_state_v1";
    var ITUNES_ATTRIBUTION = "Preview provided by Apple Music / iTunes";

    var audio = document.getElementById("empath-audio");
    var playerBar = document.getElementById("empath-player-bar");
    if (!audio || !playerBar) {
        return;
    }

    var titleEl = document.getElementById("empath-track-title");
    var artistEl = document.getElementById("empath-track-artist");
    var artworkWrapEl = document.getElementById("empath-artwork-wrap");
    var attributionRowEl = document.getElementById("empath-attribution-row");
    var attributionTextEl = document.getElementById("empath-attribution-text");
    var storeLinkEl = document.getElementById("empath-store-link");
    var playBtn = document.getElementById("empath-play-btn");
    var replayBtn = document.getElementById("empath-replay-btn");
    var statusEl = document.getElementById("empath-player-status");
    var currentTimeEl = document.getElementById("empath-current-time");
    var durationEl = document.getElementById("empath-duration");
    var seekEl = document.getElementById("empath-seek");
    var muteBtn = document.getElementById("empath-mute-btn");
    var volumeEl = document.getElementById("empath-volume");
    var volumeValueEl = document.getElementById("empath-volume-value");

    var selectionId = 0;
    var hasLoadedMetadata = false;
    var isScrubbing = false;
    var activeTrack = null;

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
        img.alt = (title ? title + " artwork" : "Track artwork");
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

    function persistState() {
        try {
            var payload = {
                track: activeTrack,
                volume: audio.volume,
                muted: audio.muted,
            };
            window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
        } catch (_err) {
            /* sessionStorage unavailable or quota exceeded */
        }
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

    function normalizeTrackInput(raw) {
        var item = raw || {};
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
            title: title,
            artist: artist,
            album: album,
            artworkUrl: artworkUrl,
            previewUrl: previewUrl,
            provider: provider,
            storeUrl: storeUrl,
        };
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
            setStatus("Ready to preview (30s sample)", false);
            return;
        }

        setStatus("Loading preview...", false);
        var playPromise;
        try {
            playPromise = audio.play();
        } catch (syncErr) {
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
                    setStatus("Playing preview", false);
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
                        setStatus("Press Play to start preview", false);
                        updateTransportUI();
                        return;
                    }
                    setStatus("Preview unavailable (audio failed to load)", true);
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
            togglePlay();
            return;
        }
        loadTrack(normalized, true);
    }

    function togglePlay() {
        if (!activeTrack || !activeTrack.previewUrl) {
            setStatus("Select a track with an audio preview first", false);
            return;
        }
        if (!audio.paused && !audio.ended) {
            audio.pause();
            return;
        }
        if (audio.ended) {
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
                    setStatus("Browser blocked playback — click Play again", false);
                } else if (errName !== "AbortError") {
                    setStatus("Preview unavailable (audio failed to load)", true);
                }
                updateTransportUI();
            });
        }
    }

    function replay() {
        if (!activeTrack || !activeTrack.previewUrl) {
            return;
        }
        audio.currentTime = 0;
        if (currentTimeEl) {
            currentTimeEl.textContent = "0:00";
        }
        if (seekEl) {
            seekEl.value = "0";
        }
        if (audio.paused) {
            togglePlay();
        }
    }

    /* Audio Element Event Listeners (Gated by selectionId & loadedmetadata) */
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

    audio.addEventListener("timeupdate", function () {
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

    audio.addEventListener("play", function () {
        setStatus("Playing preview", false);
        updateTransportUI();
    });

    audio.addEventListener("pause", function () {
        if (!audio.ended && activeTrack && activeTrack.previewUrl) {
            setStatus("Paused", false);
        }
        updateTransportUI();
    });

    audio.addEventListener("ended", function () {
        setStatus("Preview finished — replay or open store link", false);
        updateTransportUI();
    });

    audio.addEventListener("error", function () {
        if (!activeTrack || !activeTrack.previewUrl) {
            return;
        }
        resetTimelineUI();
        setStatus("Preview unavailable (stream failed to load)", true);
        updateTransportUI();
    });

    /* Transport & Volume UI Bindings */
    if (playBtn) {
        playBtn.addEventListener("click", function () {
            togglePlay();
        });
    }

    if (replayBtn) {
        replayBtn.addEventListener("click", function () {
            replay();
        });
    }

    if (seekEl) {
        seekEl.addEventListener("input", function () {
            if (!hasLoadedMetadata) {
                return;
            }
            isScrubbing = true;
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

    /* Delegated [data-play-track] Click Handler */
    document.addEventListener("click", function (event) {
        var trigger = event.target.closest("[data-play-track]");
        if (!trigger || trigger.disabled) {
            return;
        }
        event.preventDefault();
        playTrack({
            title: trigger.getAttribute("data-title") || "",
            artist: trigger.getAttribute("data-artist") || "",
            album: trigger.getAttribute("data-album") || "",
            artworkUrl: trigger.getAttribute("data-artwork") || "",
            previewUrl: trigger.getAttribute("data-preview-url") || "",
            provider: trigger.getAttribute("data-provider") || "curator",
            storeUrl: trigger.getAttribute("data-store-url") || "",
        });
    });

    /* Restore Session State Across Server-Rendered Page Navigations */
    (function restoreSessionState() {
        try {
            var raw = window.sessionStorage.getItem(STORAGE_KEY);
            if (!raw) {
                updateVolumeUI();
                updateTransportUI();
                return;
            }
            var saved = JSON.parse(raw);
            if (saved && typeof saved.volume === "number" && Number.isFinite(saved.volume)) {
                audio.volume = Math.max(0, Math.min(1, saved.volume));
            }
            if (saved && typeof saved.muted === "boolean") {
                audio.muted = saved.muted;
            }
            updateVolumeUI();

            if (saved && saved.track && saved.track.title) {
                loadTrack(saved.track, false);
            } else {
                updateTransportUI();
            }
        } catch (_err) {
            updateVolumeUI();
            updateTransportUI();
        }
    })();

    window.EmpathPlayer = {
        playTrack: playTrack,
        togglePlay: togglePlay,
        replay: replay,
        syncHighlights: syncTriggerHighlights,
        getState: function () {
            return {
                selectionId: selectionId,
                hasLoadedMetadata: hasLoadedMetadata,
                track: activeTrack,
            };
        },
    };
})();
