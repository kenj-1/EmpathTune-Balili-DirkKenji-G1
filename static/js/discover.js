/* EmpathTune Discover Page Source Tabs & Live Apple Music / iTunes Preview Search */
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

    function initDiscoverSourceTabs() {
        var catalogSection = document.getElementById("discover-catalog-section");
        var panel = document.getElementById("live-music-search");
        var sourceBtns = document.querySelectorAll("[data-discover-source]");
        if (!sourceBtns.length) {
            return;
        }

        for (var sIdx = 0; sIdx < sourceBtns.length; sIdx += 1) {
            if (sourceBtns[sIdx].getAttribute("data-discover-tab-bound") === "1") {
                continue;
            }
            sourceBtns[sIdx].setAttribute("data-discover-tab-bound", "1");
            sourceBtns[sIdx].addEventListener("click", function () {
                var mode = this.getAttribute("data-discover-source") || "all";
                for (var j = 0; j < sourceBtns.length; j += 1) {
                    sourceBtns[j].classList.toggle("is-active", sourceBtns[j] === this);
                }
                if (catalogSection) {
                    catalogSection.hidden = mode === "itunes";
                }
                if (panel) {
                    panel.hidden = mode === "catalog";
                    if (mode === "itunes") {
                        var sIn = document.getElementById("live-search-input");
                        if (sIn) {
                            sIn.focus();
                        }
                    }
                }
            });
        }
    }

    function initLiveMusicSearch() {
        var panel = document.getElementById("live-music-search");
        if (!panel || panel.getAttribute("data-discover-bound") === "1") {
            return;
        }
        panel.setAttribute("data-discover-bound", "1");

        var searchUrl = panel.getAttribute("data-search-url");
        var importUrl = panel.getAttribute("data-import-url");
        var feelingTemplate = panel.getAttribute("data-feeling-url-template") || "/music/track/0/feeling/";
        var form = document.getElementById("live-search-form");
        var input = document.getElementById("live-search-input");
        var submitBtn = document.getElementById("live-search-submit");
        var statusBanner = document.getElementById("live-search-status");
        var resultsGrid = document.getElementById("live-search-results");
        var chips = panel.querySelectorAll("[data-quick-search]");

        var activeSearchSeq = 0;
        var activeAbortController = null;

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
                return { ok: resp.ok, status: resp.status, data: parsed };
            });
        }

        function setBanner(message, tone) {
            if (!statusBanner) {
                return;
            }
            statusBanner.textContent = message || "";
            statusBanner.classList.remove("is-ok", "is-error");
            if (tone === "ok") {
                statusBanner.classList.add("is-ok");
            } else if (tone === "error") {
                statusBanner.classList.add("is-error");
            }
        }

        function buildFeelingUrlFromTrackId(trackId) {
            return feelingTemplate.replace("/0/", "/" + encodeURIComponent(String(trackId)) + "/");
        }

        function renderSearchSkeleton(count) {
            if (!resultsGrid) {
                return;
            }
            resultsGrid.textContent = "";
            var total = count || 4;
            for (var s = 0; s < total; s += 1) {
                var skCard = document.createElement("div");
                skCard.className = "empath-skeleton-card";
                skCard.setAttribute("aria-hidden", "true");

                var artSk = document.createElement("div");
                artSk.className = "empath-skeleton";
                artSk.style.aspectRatio = "1 / 1";
                artSk.style.width = "100%";

                var titleSk = document.createElement("div");
                titleSk.className = "empath-skeleton";
                titleSk.style.height = "16px";
                titleSk.style.width = "76%";

                var artistSk = document.createElement("div");
                artistSk.className = "empath-skeleton";
                artistSk.style.height = "12px";
                artistSk.style.width = "52%";

                var btnSk = document.createElement("div");
                btnSk.className = "empath-skeleton";
                btnSk.style.height = "32px";
                btnSk.style.width = "100%";
                btnSk.style.borderRadius = "9999px";
                btnSk.style.marginTop = "auto";

                skCard.appendChild(artSk);
                skCard.appendChild(titleSk);
                skCard.appendChild(artistSk);
                skCard.appendChild(btnSk);
                resultsGrid.appendChild(skCard);
            }
        }

        function importTrackMetadata(item) {
            return fetch(importUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
                body: JSON.stringify({
                    external_id: item.external_id,
                    title: item.title,
                    artist: item.artist,
                    album: item.album || "",
                    genre: item.genre || "",
                    artwork_url: item.artwork_url || "",
                    preview_url: item.preview_url || "",
                    duration_seconds: item.duration_seconds || 30,
                    store_url: item.store_url || "",
                    source_provider: item.source_provider || "itunes",
                }),
            }).then(readJsonResponse);
        }

        function handleImportAndRedirect(item, buttonEl) {
            if (!importUrl || buttonEl.disabled) {
                return;
            }
            var originalText = buttonEl.textContent;
            buttonEl.disabled = true;
            buttonEl.textContent = "Opening...";

            importTrackMetadata(item)
                .then(function (result) {
                    if (!document.body.contains(panel)) {
                        return;
                    }
                    if (!result.ok || !result.data || result.data.status !== "ok") {
                        setBanner((result.data && result.data.message) || "Could not prepare track.", "error");
                        buttonEl.disabled = false;
                        buttonEl.textContent = originalText;
                        return;
                    }
                    var targetUrl = result.data.feeling_url || (result.data.track && result.data.track.id ? buildFeelingUrlFromTrackId(result.data.track.id) : "");
                    if (targetUrl) {
                        if (window.EmpathPlayer && typeof window.EmpathPlayer.navigate === "function") {
                            window.EmpathPlayer.navigate(targetUrl);
                        } else {
                            window.location.assign(targetUrl);
                        }
                        return;
                    }
                    buttonEl.disabled = false;
                    buttonEl.textContent = originalText;
                })
                .catch(function () {
                    setBanner("Network error while importing track.", "error");
                    buttonEl.disabled = false;
                    buttonEl.textContent = originalText;
                });
        }

        function handleImportAndQueue(item, buttonEl, playNextFlag) {
            if (!importUrl || buttonEl.disabled) {
                return;
            }
            var originalText = buttonEl.textContent;
            buttonEl.disabled = true;
            buttonEl.textContent = "...";

            importTrackMetadata(item)
                .then(function (result) {
                    if (!result.ok || !result.data || result.data.status !== "ok" || !result.data.track) {
                        setBanner((result.data && result.data.message) || "Could not queue track.", "error");
                        buttonEl.disabled = false;
                        buttonEl.textContent = originalText;
                        return;
                    }
                    var imported = result.data.track;
                    item.catalog_track_id = imported.id;
                    if (window.EmpathPlayer && typeof window.EmpathPlayer.enqueueTrack === "function") {
                        window.EmpathPlayer.enqueueTrack(imported, { next: Boolean(playNextFlag) });
                    }
                    buttonEl.textContent = "✓ Queued";
                    window.setTimeout(function () {
                        buttonEl.disabled = false;
                        buttonEl.textContent = originalText;
                    }, 1100);
                })
                .catch(function () {
                    setBanner("Network error while queueing track.", "error");
                    buttonEl.disabled = false;
                    buttonEl.textContent = originalText;
                });
        }

        function createResultCard(item) {
            var card = document.createElement("article");
            card.className = "empath-vtrack-card";

            var artWrap = document.createElement("div");
            artWrap.className = "empath-vtrack-card__art";
            var safeArt = sanitizeHttpUrl(item.artwork_url);
            var safePreview = sanitizeHttpUrl(item.preview_url);
            var safeStore = sanitizeHttpUrl(item.store_url);
            var playable = Boolean(safePreview && (item.source_provider !== "itunes" || safeStore));

            if (safeArt) {
                var img = document.createElement("img");
                img.src = safeArt.replace(/100x100bb/i, "300x300bb");
                img.alt = (item.title || "Track") + " artwork";
                img.loading = "lazy";
                img.addEventListener("error", function () {
                    artWrap.textContent = "♪";
                });
                artWrap.appendChild(img);
            } else {
                artWrap.textContent = "♪";
            }

            if (!playable) {
                var overlay = document.createElement("span");
                overlay.className = "empath-vtrack-card__unavail-overlay";
                overlay.textContent = "Preview unavailable";
                artWrap.appendChild(overlay);
            }

            var body = document.createElement("div");
            body.className = "empath-vtrack-card__body";

            var metaWrap = document.createElement("div");
            metaWrap.className = "min-w-0";

            var titleText = item.title || "Untitled Track";
            var titleEl = document.createElement("div");
            titleEl.className = "empath-vtrack-card__title empath-truncate-1";
            titleEl.title = titleText;
            titleEl.textContent = titleText;

            var artistText = item.artist || "Unknown Artist";
            var artistEl = document.createElement("div");
            artistEl.className = "empath-vtrack-card__artist empath-truncate-1";
            artistEl.title = artistText;
            artistEl.textContent = artistText;

            metaWrap.appendChild(titleEl);
            metaWrap.appendChild(artistEl);
            body.appendChild(metaWrap);

            if (item.genre) {
                var badgeRow = document.createElement("div");
                badgeRow.className = "d-flex flex-wrap gap-1";
                var genreTag = document.createElement("span");
                genreTag.className = "empath-mood-tag";
                genreTag.textContent = item.genre;
                badgeRow.appendChild(genreTag);
                body.appendChild(badgeRow);
            }

            var attributionDiv = document.createElement("div");
            attributionDiv.className = "empath-result-card__attribution mt-auto";

            var attributionCopy = document.createElement("span");
            attributionCopy.className = "empath-result-card__attribution-copy";
            attributionCopy.textContent = item.attribution || "Preview provided by Apple Music / iTunes";
            attributionDiv.appendChild(attributionCopy);

            if (safeStore) {
                var sepSpan = document.createElement("span");
                sepSpan.setAttribute("aria-hidden", "true");
                sepSpan.textContent = "·";
                attributionDiv.appendChild(sepSpan);

                var storeAnchor = document.createElement("a");
                storeAnchor.href = safeStore;
                storeAnchor.target = "_blank";
                storeAnchor.rel = "noopener noreferrer";
                storeAnchor.className = "empath-result-card__store-link";
                storeAnchor.textContent = "Apple Music ↗";
                attributionDiv.appendChild(storeAnchor);
            }
            body.appendChild(attributionDiv);

            var actions = document.createElement("div");
            actions.className = "empath-vtrack-card__actions";

            if (playable) {
                var playBtn = document.createElement("button");
                playBtn.type = "button";
                playBtn.className = "btn btn-sm empath-play-trigger w-100 py-2";
                playBtn.setAttribute("data-play-track", "");
                playBtn.setAttribute("data-track-id", item.catalog_track_id ? String(item.catalog_track_id) : "");
                playBtn.setAttribute("data-title", item.title || "");
                playBtn.setAttribute("data-artist", item.artist || "");
                playBtn.setAttribute("data-album", item.album || "");
                playBtn.setAttribute("data-genre", item.genre || "");
                playBtn.setAttribute("data-artwork", safeArt);
                playBtn.setAttribute("data-preview-url", safePreview);
                playBtn.setAttribute("data-provider", item.source_provider || "itunes");
                playBtn.setAttribute("data-store-url", safeStore);
                playBtn.textContent = "Play Preview";
                playBtn.addEventListener("click", function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    if (window.EmpathPlayer && typeof window.EmpathPlayer.playTrack === "function") {
                        window.EmpathPlayer.playTrack({
                            id: item.catalog_track_id || null,
                            title: item.title || "",
                            artist: item.artist || "",
                            album: item.album || "",
                            genre: item.genre || "",
                            artworkUrl: safeArt,
                            previewUrl: safePreview,
                            provider: item.source_provider || "itunes",
                            storeUrl: safeStore,
                        });
                    }
                });
                actions.appendChild(playBtn);
            } else {
                var unavail = document.createElement("span");
                unavail.className = "empath-preview-unavailable w-100 py-2";
                unavail.setAttribute("aria-disabled", "true");
                unavail.textContent = "Preview unavailable";
                actions.appendChild(unavail);
            }

            var subRow = document.createElement("div");
            subRow.className = "empath-vtrack-card__subactions";

            if (playable) {
                var queueBtn = document.createElement("button");
                queueBtn.type = "button";
                queueBtn.className = "btn btn-sm empath-queue-trigger";
                queueBtn.textContent = "+ Queue";
                queueBtn.addEventListener("click", function () {
                    handleImportAndQueue(item, queueBtn, false);
                });
                subRow.appendChild(queueBtn);
            }

            var addFeelingBtn = document.createElement("button");
            addFeelingBtn.type = "button";
            addFeelingBtn.className = "btn btn-outline-light btn-sm";
            addFeelingBtn.textContent = "+ Feeling";
            addFeelingBtn.addEventListener("click", function () {
                handleImportAndRedirect(item, addFeelingBtn);
            });
            subRow.appendChild(addFeelingBtn);
            actions.appendChild(subRow);

            card.appendChild(artWrap);
            card.appendChild(body);
            card.appendChild(actions);
            return card;
        }

        function executeSearch(rawQuery) {
            var query = (rawQuery || "").trim();
            if (!query) {
                resultsGrid.textContent = "";
                setBanner("Enter a song, artist, or album to search.", "idle");
                return;
            }

            var seq = ++activeSearchSeq;
            if (activeAbortController) {
                activeAbortController.abort();
            }
            if (typeof window.AbortController === "function") {
                activeAbortController = new window.AbortController();
            }

            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = "Searching...";
            }
            renderSearchSkeleton(4);
            setBanner('Searching "' + query + '"...', "idle");

            var url = searchUrl + "?q=" + encodeURIComponent(query);
            var fetchOptions = {
                method: "GET",
                credentials: "same-origin",
                headers: { "Accept": "application/json" },
            };
            if (activeAbortController) {
                fetchOptions.signal = activeAbortController.signal;
            }

            fetch(url, fetchOptions)
                .then(readJsonResponse)
                .then(function (res) {
                    if (!res.ok || !res.data) {
                        throw new Error("HTTP " + res.status);
                    }
                    var payload = res.data;
                    if (seq !== activeSearchSeq) {
                        return;
                    }
                    resultsGrid.textContent = "";
                    var items = Array.isArray(payload.results) ? payload.results : [];
                    if (payload.status === "error") {
                        setBanner(payload.message || "Live search unavailable.", "error");
                        return;
                    }
                    if (items.length === 0) {
                        setBanner(payload.message || ('No matches for "' + query + '".'), "idle");
                        return;
                    }
                    for (var i = 0; i < items.length; i += 1) {
                        resultsGrid.appendChild(createResultCard(items[i]));
                    }
                    if (window.EmpathPlayer && typeof window.EmpathPlayer.syncHighlights === "function") {
                        window.EmpathPlayer.syncHighlights();
                    }
                    setBanner(payload.message || (items.length + " preview(s) found."), "ok");
                })
                .catch(function (err) {
                    if (err && err.name === "AbortError") {
                        return;
                    }
                    if (seq !== activeSearchSeq) {
                        return;
                    }
                    resultsGrid.textContent = "";
                    setBanner("Live search is temporarily unavailable.", "error");
                })
                .finally(function () {
                    if (seq === activeSearchSeq && submitBtn) {
                        submitBtn.disabled = false;
                        submitBtn.textContent = "Search";
                    }
                });
        }

        if (form) {
            form.addEventListener("submit", function (ev) {
                ev.preventDefault();
                executeSearch(input ? input.value : "");
            });
        }

        for (var i = 0; i < chips.length; i += 1) {
            chips[i].addEventListener("click", function () {
                var q = this.getAttribute("data-quick-search") || "";
                if (input) {
                    input.value = q;
                }
                executeSearch(q);
            });
        }

        var params = new URLSearchParams(window.location.search);
        var urlQuery = (params.get("q") || "").trim();
        if (urlQuery) {
            if (input) {
                input.value = urlQuery;
            }
            executeSearch(urlQuery);
        }
    }

    function initDiscoverPage() {
        initDiscoverSourceTabs();
        initLiveMusicSearch();
    }

    initDiscoverPage();
    document.addEventListener("empathtune:page-loaded", initDiscoverPage);
})();
