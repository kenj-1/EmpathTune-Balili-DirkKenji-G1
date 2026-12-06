(function () {
    "use strict";

    var pill = document.getElementById("empath-sync-status-pill");
    var textEl = document.getElementById("empath-sync-status-text");
    if (!pill || !textEl) {
        return;
    }

    var statusUrl = pill.getAttribute("data-sync-status-url");
    if (!statusUrl) {
        return;
    }

    var wasActive = false;
    var hideTimer = null;
    var pollTimer = null;
    var inFlight = false;

    function clearHideTimer() {
        if (hideTimer !== null) {
            window.clearTimeout(hideTimer);
            hideTimer = null;
        }
    }

    function applyState(data) {
        if (!data || data.status !== "ok") {
            return;
        }
        var pending = Number(data.pending_count || 0);
        var isSyncing = Boolean(data.is_syncing);
        var dbHealthy = data.db_healthy !== false;

        clearHideTimer();
        pill.classList.remove("is-syncing", "is-queued", "is-synced");

        if (isSyncing) {
            wasActive = true;
            pill.classList.add("is-syncing");
            textEl.textContent =
                pending > 0
                    ? "Syncing " + pending + " update" + (pending === 1 ? "" : "s") + "..."
                    : "Syncing your library...";
            pill.hidden = false;
            return;
        }

        if (pending > 0) {
            wasActive = true;
            pill.classList.add("is-queued");
            textEl.textContent = dbHealthy
                ? pending + " waiting to sync"
                : pending + " saved offline";
            pill.hidden = false;
            return;
        }

        if (wasActive) {
            wasActive = false;
            pill.classList.add("is-synced");
            textEl.textContent = "All changes saved ✓";
            pill.hidden = false;
            hideTimer = window.setTimeout(function () {
                pill.hidden = true;
                pill.classList.remove("is-synced");
            }, 2500);
            return;
        }

        pill.hidden = true;
    }

    function scheduleNextPoll(delayMs) {
        if (pollTimer !== null) {
            window.clearTimeout(pollTimer);
        }
        pollTimer = window.setTimeout(fetchSyncStatus, delayMs);
    }

    function fetchSyncStatus() {
        if (inFlight || document.visibilityState === "hidden") {
            scheduleNextPoll(20000);
            return;
        }
        inFlight = true;
        fetch(statusUrl, {
            method: "GET",
            credentials: "same-origin",
            headers: { Accept: "application/json" },
        })
            .then(function (resp) {
                if (!resp.ok) {
                    throw new Error("Status check failed");
                }
                return resp.json();
            })
            .then(function (data) {
                applyState(data);
                var hasPending = Boolean(data && (data.pending_count > 0 || data.is_syncing));
                scheduleNextPoll(hasPending ? 8000 : 20000);
            })
            .catch(function () {
                scheduleNextPoll(20000);
            })
            .finally(function () {
                inFlight = false;
            });
    }

    document.addEventListener("empathtune:outbox-updated", function () {
        fetchSyncStatus();
    });

    document.addEventListener("empathtune:page-loaded", function () {
        if (wasActive) {
            fetchSyncStatus();
        }
    });

    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "visible") {
            fetchSyncStatus();
        }
    });

    fetchSyncStatus();
})();
