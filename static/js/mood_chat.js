/* EmpathTune Conversational English/Taglish Mood Chat Controller */
(function () {
    "use strict";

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

    function initMoodChatWidget(widget) {
        var apiUrl = widget.getAttribute("data-mood-chat-url") || "/music/api/mood-chat/";
        var form = widget.querySelector("[data-mood-chat-form]");
        var input = widget.querySelector("[data-mood-chat-input]");
        var submitBtn = widget.querySelector("[data-mood-chat-submit]");
        var chips = widget.querySelectorAll("[data-mood-chip]");
        var statusEl = widget.querySelector("[data-mood-chat-status]");

        var interpWrap = widget.querySelector("[data-mood-chat-interpretation]");
        var detectedEl = widget.querySelector("[data-intent-detected]");
        var desiredEl = widget.querySelector("[data-intent-desired]");
        var avoidedEl = widget.querySelector("[data-intent-avoided]");
        var confidenceEl = widget.querySelector("[data-intent-confidence]");

        var clarifWrap = widget.querySelector("[data-mood-chat-clarification]");
        var clarifQuestionEl = widget.querySelector("[data-clarification-question]");
        var clarifChoicesEl = widget.querySelector("[data-clarification-choices]");

        var resultsWrap = widget.querySelector("[data-mood-chat-results-wrap]");
        var countEl = widget.querySelector("[data-mood-chat-count]");
        var playNowBtn = widget.querySelector("[data-mood-play-now]");
        var loadQueueBtn = widget.querySelector("[data-mood-load-queue]");
        var resultsGrid = widget.querySelector("[data-mood-chat-results]");

        var feedbackBar = widget.querySelector("[data-mood-feedback-bar]");
        var feedbackBtns = widget.querySelectorAll("[data-session-feedback]");
        var feedbackAckEl = widget.querySelector("[data-mood-feedback-ack]");

        var currentRecommendations = [];
        var currentPlayableMoodQueue = [];
        var currentInterpretation = null;
        var lastSubmittedPrompt = "";
        var requestSeq = 0;

        function getCsrfToken() {
            var tokenInput = form ? form.querySelector("input[name='csrfmiddlewaretoken']") : null;
            if (tokenInput && tokenInput.value) {
                return tokenInput.value;
            }
            var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
            return match ? decodeURIComponent(match[1]) : "";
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
                return { ok: resp.ok, status: resp.status, data: parsed, body: parsed };
            });
        }

        function setStatusBanner(message, tone) {
            if (!statusEl) {
                return;
            }
            if (!message) {
                statusEl.textContent = "";
                statusEl.hidden = true;
                statusEl.classList.remove("is-ok", "is-error");
                return;
            }
            statusEl.textContent = message;
            statusEl.classList.remove("is-ok", "is-error");
            if (tone === "ok") {
                statusEl.classList.add("is-ok");
            } else if (tone === "error") {
                statusEl.classList.add("is-error");
            }
            statusEl.hidden = false;
        }

        function isPlayableItem(item) {
            if (!item) {
                return false;
            }
            var safePreview = sanitizeHttpUrl(item.preview_url);
            if (!safePreview) {
                return false;
            }
            var provider = String(item.source_provider || "curator").toLowerCase();
            if (provider === "itunes" && !sanitizeHttpUrl(item.store_url)) {
                return false;
            }
            return true;
        }

        function toPlayerTrack(item) {
            return {
                id: item.id || null,
                title: item.title || "Untitled Track",
                artist: item.artist || "Unknown Artist",
                album: item.album || "",
                genre: item.genre || "",
                artworkUrl: sanitizeHttpUrl(item.artwork_url),
                previewUrl: sanitizeHttpUrl(item.preview_url),
                provider: item.source_provider || "curator",
                storeUrl: sanitizeHttpUrl(item.store_url),
                reason: item.reason || item.explanation || "",
            };
        }

        function renderInterpretation(interp) {
            if (!interpWrap || !interp) {
                if (interpWrap) {
                    interpWrap.hidden = true;
                }
                return;
            }
            var detectedList = interp.current_mood_labels && interp.current_mood_labels.length
                ? interp.current_mood_labels
                : interp.target_mood_labels || [];
            var desiredList = interp.desired_mood_labels && interp.desired_mood_labels.length
                ? interp.desired_mood_labels
                : interp.target_mood_labels || [];
            var avoidedList = interp.avoided_mood_labels || [];
            var pct = Math.round(Number(interp.confidence || 0) * 100);

            if (detectedEl) {
                detectedEl.textContent = detectedList.length ? detectedList.join(", ") : "Open";
            }
            if (desiredEl) {
                var desiredText = desiredList.length ? desiredList.join(", ") : "Balanced";
                if (interp.activity) {
                    desiredText += " (" + interp.activity + ")";
                }
                desiredEl.textContent = desiredText;
            }
            if (avoidedEl) {
                avoidedEl.textContent = avoidedList.length ? avoidedList.join(", ") : "None";
            }
            if (confidenceEl) {
                confidenceEl.textContent = pct + "%";
            }
            interpWrap.hidden = false;
        }

        function renderClarification(question, choices) {
            if (!clarifWrap) {
                return;
            }
            if (!question) {
                clarifWrap.hidden = true;
                return;
            }
            if (clarifQuestionEl) {
                clarifQuestionEl.textContent = question;
            }
            if (clarifChoicesEl) {
                clarifChoicesEl.textContent = "";
                var list = Array.isArray(choices) ? choices : [];
                list.forEach(function (choice) {
                    var btn = document.createElement("button");
                    btn.type = "button";
                    btn.className = "empath-chip";
                    btn.textContent = choice.label || choice.prompt || "Try this vibe";
                    btn.addEventListener("click", function (ev) {
                        ev.preventDefault();
                        ev.stopPropagation();
                        var promptVal = choice.prompt || choice.label || "";
                        if (input) {
                            input.value = promptVal;
                        }
                        submitMoodPrompt(promptVal);
                    });
                    clarifChoicesEl.appendChild(btn);
                });
            }
            clarifWrap.hidden = false;
        }

        function buildRecommendationCard(item) {
            var col = document.createElement("div");
            col.className = "col-md-6 col-lg-4 d-flex";

            var card = document.createElement("article");
            card.className = "empath-result-card";

            var topWrap = document.createElement("div");
            topWrap.className = "min-w-0 d-flex flex-column gap-2";

            var topRow = document.createElement("div");
            topRow.className = "empath-result-card__top";

            var artWrap = document.createElement("div");
            artWrap.className = "empath-result-card__art";
            var safeArt = sanitizeHttpUrl(item.artwork_url);
            if (safeArt) {
                var img = document.createElement("img");
                img.src = safeArt;
                img.alt = (item.title || "Track") + " artwork";
                img.loading = "lazy";
                img.addEventListener("error", function () {
                    artWrap.textContent = "♪";
                });
                artWrap.appendChild(img);
            } else {
                artWrap.textContent = "♪";
            }

            var info = document.createElement("div");
            info.className = "empath-result-card__info";

            var titleEl = document.createElement("div");
            titleEl.className = "empath-result-card__title";
            titleEl.title = item.title || "Untitled Track";
            titleEl.textContent = item.title || "Untitled Track";

            var artistEl = document.createElement("div");
            artistEl.className = "empath-result-card__artist";
            artistEl.title = item.artist || "Unknown Artist";
            artistEl.textContent = item.artist || "Unknown Artist";

            info.appendChild(titleEl);
            info.appendChild(artistEl);

            var safeStore = sanitizeHttpUrl(item.store_url);
            var provider = String(item.source_provider || "curator").toLowerCase();
            if (provider === "itunes" || item.attribution) {
                var attrRow = document.createElement("div");
                attrRow.className = "empath-result-card__attribution";

                var attrCopy = document.createElement("span");
                attrCopy.className = "empath-result-card__attribution-copy";
                attrCopy.textContent = item.attribution || "Preview provided by Apple Music / iTunes";
                attrRow.appendChild(attrCopy);

                if (safeStore) {
                    var dot = document.createElement("span");
                    dot.setAttribute("aria-hidden", "true");
                    dot.textContent = "·";
                    attrRow.appendChild(dot);

                    var storeLink = document.createElement("a");
                    storeLink.href = safeStore;
                    storeLink.target = "_blank";
                    storeLink.rel = "noopener noreferrer";
                    storeLink.className = "empath-result-card__store-link";
                    storeLink.textContent = "Apple Music ↗";
                    attrRow.appendChild(storeLink);
                }
                info.appendChild(attrRow);
            }

            topRow.appendChild(artWrap);
            topRow.appendChild(info);
            topWrap.appendChild(topRow);

            if (item.explanation) {
                var badgeWrap = document.createElement("div");
                badgeWrap.className = "min-w-0";
                var badge = document.createElement("span");
                badge.className = "empath-explanation-badge";
                badge.title = item.explanation;
                badge.textContent = item.explanation;
                badgeWrap.appendChild(badge);
                topWrap.appendChild(badgeWrap);
            }

            var actionsRow = document.createElement("div");
            actionsRow.className = "empath-result-card__actions";

            var leftActions = document.createElement("div");
            leftActions.className = "d-flex flex-wrap align-items-center gap-1";

            if (isPlayableItem(item)) {
                var safePreview = sanitizeHttpUrl(item.preview_url);
                var playBtn = document.createElement("button");
                playBtn.type = "button";
                playBtn.className = "btn btn-sm empath-play-trigger";
                playBtn.setAttribute("data-play-track", "");
                playBtn.setAttribute("data-track-id", item.id ? String(item.id) : "");
                playBtn.setAttribute("data-title", item.title || "");
                playBtn.setAttribute("data-artist", item.artist || "");
                playBtn.setAttribute("data-album", item.album || "");
                playBtn.setAttribute("data-artwork", safeArt);
                playBtn.setAttribute("data-preview-url", safePreview);
                playBtn.setAttribute("data-provider", provider);
                playBtn.setAttribute("data-store-url", safeStore);
                playBtn.textContent = "▶ Play";
                playBtn.addEventListener("click", function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    if (window.EmpathPlayer && typeof window.EmpathPlayer.playTrack === "function") {
                        window.EmpathPlayer.playTrack(toPlayerTrack(item));
                    }
                });
                leftActions.appendChild(playBtn);

                var queueBtn = document.createElement("button");
                queueBtn.type = "button";
                queueBtn.className = "btn btn-sm empath-queue-trigger";
                queueBtn.textContent = "+ Queue";
                queueBtn.addEventListener("click", function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    if (window.EmpathPlayer && typeof window.EmpathPlayer.enqueueTrack === "function") {
                        window.EmpathPlayer.enqueueTrack(toPlayerTrack(item), { next: false });
                        queueBtn.textContent = "✓ Queued";
                        window.setTimeout(function () {
                            queueBtn.textContent = "+ Queue";
                        }, 1100);
                    }
                });
                leftActions.appendChild(queueBtn);
            } else {
                var unavail = document.createElement("span");
                unavail.className = "empath-preview-unavailable";
                unavail.setAttribute("aria-disabled", "true");
                unavail.textContent = "Preview unavailable";
                leftActions.appendChild(unavail);
            }

            actionsRow.appendChild(leftActions);

            if (item.feeling_url) {
                var meaningLink = document.createElement("a");
                meaningLink.href = item.feeling_url;
                meaningLink.className = "btn btn-outline-light btn-sm";
                meaningLink.textContent = "Meaning";
                actionsRow.appendChild(meaningLink);
            }

            card.appendChild(topWrap);
            card.appendChild(actionsRow);
            col.appendChild(card);
            return col;
        }

        function resetFeedbackButtons() {
            for (var i = 0; i < feedbackBtns.length; i += 1) {
                feedbackBtns[i].classList.remove("is-selected");
                feedbackBtns[i].disabled = false;
            }
            if (feedbackAckEl) {
                feedbackAckEl.textContent = "";
                feedbackAckEl.hidden = true;
            }
        }

        function renderRecommendations(items) {
            currentRecommendations = Array.isArray(items) ? items : [];
            if (!resultsWrap || !resultsGrid) {
                return;
            }
            resultsGrid.textContent = "";
            resetFeedbackButtons();

            if (!currentRecommendations.length) {
                resultsWrap.hidden = true;
                if (feedbackBar) {
                    feedbackBar.hidden = true;
                }
                return;
            }

            var playableCount = currentRecommendations.filter(isPlayableItem).length;
            if (countEl) {
                countEl.textContent =
                    "Found " +
                    currentRecommendations.length +
                    " track" +
                    (currentRecommendations.length === 1 ? "" : "s") +
                    " for your mood (" +
                    playableCount +
                    " with 30s audio preview)";
            }

            if (playNowBtn) {
                playNowBtn.disabled = playableCount === 0;
            }
            if (loadQueueBtn) {
                loadQueueBtn.disabled = playableCount === 0;
            }

            currentRecommendations.forEach(function (item) {
                resultsGrid.appendChild(buildRecommendationCard(item));
            });

            if (window.EmpathPlayer && typeof window.EmpathPlayer.syncHighlights === "function") {
                window.EmpathPlayer.syncHighlights();
            }

            resultsWrap.hidden = false;
            if (feedbackBar) {
                feedbackBar.hidden = false;
            }
        }

        function submitMoodPrompt(rawPrompt) {
            var promptText = String(rawPrompt || "").trim();
            lastSubmittedPrompt = promptText;
            var seq = ++requestSeq;

            if (
                window.EmpathPlayer &&
                typeof window.EmpathPlayer.unlockAudioGesture === "function"
            ) {
                window.EmpathPlayer.unlockAudioGesture();
            }
            var capturedPlayerSelection =
                window.EmpathPlayer && typeof window.EmpathPlayer.getState === "function"
                    ? window.EmpathPlayer.getState().selectionId
                    : null;

            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = "Tuning...";
            }
            setStatusBanner("", "idle");

            fetch(apiUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    Accept: "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
                body: JSON.stringify({ prompt: promptText }),
            })
                .then(readJsonResponse)
                .then(function (res) {
                    if (seq !== requestSeq) {
                        return;
                    }
                    if (!res.ok || !res.data || res.data.status !== "ok") {
                        var errMsg =
                            (res.data && res.data.message) ||
                            "Could not tune your mood right now. Please try again.";
                        setStatusBanner(errMsg, "error");
                        return;
                    }

                    var payload = res.data;
                    currentInterpretation = payload.interpretation || null;
                    renderInterpretation(payload.interpretation);

                    if (payload.needs_clarification) {
                        currentPlayableMoodQueue = [];
                        renderClarification(
                            payload.clarification_question,
                            payload.clarification_choices
                        );
                        renderRecommendations([]);
                        setStatusBanner(
                            "Tell us a little more about the vibe you want below — current playback and your Up Next queue remain unchanged.",
                            "idle"
                        );
                        return;
                    }

                    renderClarification("", []);
                    var recs = Array.isArray(payload.recommendations)
                        ? payload.recommendations
                        : [];
                    var playableQueue =
                        Array.isArray(payload.playable_queue) && payload.playable_queue.length
                            ? payload.playable_queue.filter(isPlayableItem)
                            : recs.filter(isPlayableItem);
                    var explicitAutoplay =
                        payload.autoplay_track && isPlayableItem(payload.autoplay_track)
                            ? payload.autoplay_track
                            : playableQueue[0] || null;
                    if (!playableQueue.length && explicitAutoplay) {
                        playableQueue = [explicitAutoplay];
                    }
                    currentPlayableMoodQueue = playableQueue;
                    renderRecommendations(recs);

                    if (!playableQueue.length) {
                        // Zero playable tracks for this mood: never interrupt current playback or wipe Up Next
                        if (recs.length > 0) {
                            setStatusBanner(
                                "Matched " +
                                    recs.length +
                                    " track" +
                                    (recs.length === 1 ? "" : "s") +
                                    " for this mood, but none have a playable 30s audio preview yet — current playback and Up Next were kept intact.",
                                "idle"
                            );
                        } else {
                            setStatusBanner(
                                "No playable tracks in your catalog matched that mood yet — current playback and Up Next were kept intact.",
                                "idle"
                            );
                        }
                        return;
                    }

                    var targetMoods =
                        currentInterpretation && Array.isArray(currentInterpretation.target_moods)
                            ? currentInterpretation.target_moods
                            : [];
                    var avoidedMoods =
                        currentInterpretation && Array.isArray(currentInterpretation.avoided_moods)
                            ? currentInterpretation.avoided_moods
                            : [];
                    var primaryMood = targetMoods.length ? targetMoods[0] : "";
                    var latestPlayerSelection =
                        window.EmpathPlayer && typeof window.EmpathPlayer.getState === "function"
                            ? window.EmpathPlayer.getState().selectionId
                            : null;
                    if (
                        capturedPlayerSelection !== null &&
                        latestPlayerSelection !== null &&
                        latestPlayerSelection !== capturedPlayerSelection
                    ) {
                        setStatusBanner(
                            "Matched tracks ready below — kept your newer track playing.",
                            "ok"
                        );
                        return;
                    }

                    if (
                        window.EmpathPlayer &&
                        typeof window.EmpathPlayer.applyMoodSession === "function"
                    ) {
                        var applied = window.EmpathPlayer.applyMoodSession({
                            autoplayTrack: explicitAutoplay,
                            tracks: playableQueue,
                            targetMood: primaryMood,
                            avoidedMoods: avoidedMoods,
                        });
                        if (applied && applied.played && applied.leadTrack) {
                            setStatusBanner(
                                'Now playing "' +
                                    applied.leadTrack.title +
                                    '" by ' +
                                    applied.leadTrack.artist +
                                    (applied.queuedCount > 0
                                        ? " · Added " +
                                          applied.queuedCount +
                                          " mood match" +
                                          (applied.queuedCount === 1 ? "" : "es") +
                                          " to Up Next."
                                        : "."),
                                "ok"
                            );
                        }
                    } else if (
                        window.EmpathPlayer &&
                        typeof window.EmpathPlayer.playTrack === "function"
                    ) {
                        window.EmpathPlayer.playTrack(
                            toPlayerTrack(explicitAutoplay || playableQueue[0])
                        );
                        if (typeof window.EmpathPlayer.enqueueTrack === "function") {
                            for (var qIdx = 1; qIdx < playableQueue.length; qIdx += 1) {
                                window.EmpathPlayer.enqueueTrack(
                                    toPlayerTrack(playableQueue[qIdx]),
                                    { next: false }
                                );
                            }
                        }
                    }
                })
                .catch(function () {
                    if (seq !== requestSeq) {
                        return;
                    }
                    setStatusBanner(
                        "Network error while reaching Mood Chat. Please try again.",
                        "error"
                    );
                })
                .finally(function () {
                    if (seq === requestSeq && submitBtn) {
                        submitBtn.disabled = false;
                        submitBtn.textContent = "Tune My Mood";
                    }
                });
        }

        function submitSessionFeedback(rating, clickedBtn) {
            for (var i = 0; i < feedbackBtns.length; i += 1) {
                feedbackBtns[i].classList.toggle("is-selected", feedbackBtns[i] === clickedBtn);
            }

            fetch(apiUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    Accept: "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
                body: JSON.stringify({
                    session_feedback: rating,
                }),
            })
                .then(readJsonResponse)
                .then(function (res) {
                    if (!feedbackAckEl) {
                        return;
                    }
                    if (res.ok) {
                        feedbackAckEl.textContent =
                            rating === "no"
                                ? "Noted — tell us what vibe to avoid above and we'll re-tune!"
                                : "Thanks for your feedback ✓";
                    } else {
                        feedbackAckEl.textContent = "Could not record feedback.";
                    }
                    feedbackAckEl.hidden = false;
                })
                .catch(function () {
                    if (feedbackAckEl) {
                        feedbackAckEl.textContent = "Could not record feedback.";
                        feedbackAckEl.hidden = false;
                    }
                });
        }

        if (form) {
            form.addEventListener("submit", function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                submitMoodPrompt(input ? input.value : "");
            });
        }

        if (input) {
            input.addEventListener("keydown", function (ev) {
                if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    submitMoodPrompt(input.value || "");
                }
            });
        }

        for (var cIdx = 0; cIdx < chips.length; cIdx += 1) {
            chips[cIdx].addEventListener("click", function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                var chipPrompt = this.getAttribute("data-mood-chip") || "";
                if (input) {
                    input.value = chipPrompt;
                }
                submitMoodPrompt(chipPrompt);
            });
        }

        if (playNowBtn) {
            playNowBtn.addEventListener("click", function () {
                var playable = currentRecommendations.filter(isPlayableItem);
                if (!playable.length) {
                    setStatusBanner(
                        "None of these matched tracks have a playable preview yet.",
                        "error"
                    );
                    return;
                }
                if (window.EmpathPlayer && typeof window.EmpathPlayer.playTrack === "function") {
                    window.EmpathPlayer.playTrack(toPlayerTrack(playable[0]));
                }
            });
        }

        if (loadQueueBtn) {
            loadQueueBtn.addEventListener("click", function () {
                var playable = currentPlayableMoodQueue.length
                    ? currentPlayableMoodQueue
                    : currentRecommendations.filter(isPlayableItem);
                if (!playable.length) {
                    setStatusBanner(
                        "None of these matched tracks have a playable preview yet.",
                        "error"
                    );
                    return;
                }
                if (!window.EmpathPlayer) {
                    return;
                }
                var targetMoods =
                    currentInterpretation && Array.isArray(currentInterpretation.target_moods)
                        ? currentInterpretation.target_moods
                        : [];
                var avoidedMoods =
                    currentInterpretation && Array.isArray(currentInterpretation.avoided_moods)
                        ? currentInterpretation.avoided_moods
                        : [];
                if (typeof window.EmpathPlayer.applyMoodSession === "function") {
                    window.EmpathPlayer.applyMoodSession({
                        tracks: playable,
                        targetMood: targetMoods.length ? targetMoods[0] : "",
                        avoidedMoods: avoidedMoods,
                    });
                } else {
                    if (typeof window.EmpathPlayer.playTrack === "function") {
                        window.EmpathPlayer.playTrack(toPlayerTrack(playable[0]));
                    }
                    if (typeof window.EmpathPlayer.enqueueTrack === "function") {
                        for (var i = 1; i < playable.length; i += 1) {
                            window.EmpathPlayer.enqueueTrack(toPlayerTrack(playable[i]), {
                                next: false,
                            });
                        }
                    }
                }
                setStatusBanner(
                    "Loaded " +
                        playable.length +
                        " personalized preview" +
                        (playable.length === 1 ? "" : "s") +
                        " into your player & Up Next queue (your queued songs stay first).",
                    "ok"
                );
            });
        }

        for (var fIdx = 0; fIdx < feedbackBtns.length; fIdx += 1) {
            feedbackBtns[fIdx].addEventListener("click", function () {
                var rating = this.getAttribute("data-session-feedback") || "";
                if (rating) {
                    submitSessionFeedback(rating, this);
                }
            });
        }
        widget._empathMoodController = {
            submitFromForm: function () {
                submitMoodPrompt(input ? input.value : "");
            },
            submitPrompt: submitMoodPrompt,
        };
    }

    function ensureMoodWidgetBound(widget) {
        if (!widget) {
            return null;
        }
        if (widget._empathMoodController) {
            return widget._empathMoodController;
        }
        widget.setAttribute("data-mood-chat-bound", "1");
        initMoodChatWidget(widget);
        return widget._empathMoodController || null;
    }

    function initAllMoodChatWidgets() {
        var widgets = document.querySelectorAll("[data-mood-chat-widget]");
        for (var i = 0; i < widgets.length; i += 1) {
            ensureMoodWidgetBound(widgets[i]);
        }
    }

    // Capture-phase fallback guarantees [data-mood-chat-form] can never trigger a native GET reload
    document.addEventListener(
        "submit",
        function (ev) {
            var targetForm = ev.target;
            if (
                !targetForm ||
                targetForm.tagName !== "FORM" ||
                !targetForm.hasAttribute("data-mood-chat-form")
            ) {
                return;
            }
            var widget = targetForm.closest("[data-mood-chat-widget]");
            if (widget && !widget._empathMoodController) {
                ev.preventDefault();
                ev.stopPropagation();
                var ctrl = ensureMoodWidgetBound(widget);
                if (ctrl && typeof ctrl.submitFromForm === "function") {
                    ctrl.submitFromForm();
                }
            }
        },
        true
    );

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initAllMoodChatWidgets);
    } else {
        initAllMoodChatWidgets();
    }
    document.addEventListener("empathtune:page-loaded", initAllMoodChatWidgets);
    document.addEventListener("empath:page-loaded", initAllMoodChatWidgets);
})();
