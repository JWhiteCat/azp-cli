// AZP CloudShell page policy: distinguishes automated CDP inputs from physical user inputs.
// Invoked by the native shell via Runtime.evaluate:
//   __azpShellExpect(x, y, dx, dy, press)  register expected mouse event coords (and relative delta, press=true on
//                                          mousePressed) before dispatch; called with no args before keydown
//   __azpShellSetForeground(bool)          update whether the shell window is currently in the foreground
//   __azpShellSetHideFloatingBall(bool)    hide cloud gaming floating ball & latency badge with click-through during
//                                          background or automated input
(() => {
    // Keep page visibility active even when minimized so cloud SDK heartbeats don't pause
    for (const [name, value] of [["hidden", false], ["visibilityState", "visible"]]) {
        Object.defineProperty(Document.prototype, name, {configurable: true, get: () => value});
    }

    // Optional WebGL2 disable (gated behind --disable-webgl2; default OFF)
    if (window.__azpShellDisableWebGL2) {
        const getContext = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function (type, ...args) {
            return type === "webgl2" ? null : getContext.call(this, type, ...args);
        };
    }

    const kExpectTtlMs = 1000;
    const kMaxPhysicalLockedDelta = 300;
    const expected = [];
    const expectedKeys = [];
    let foreground = true;
    let hideFloatingBall = false;
    let lastAutomatedAt = -Infinity;
    let lastPhysicalPressAt = -Infinity;

    // Hide cloud gaming floating ball & network latency badge (simple/detailed) with click-through to game canvas;
    // use visibility: hidden instead of display: none / opacity to keep layout observers and fade states intact.
    // Targets both official Manjuu 《云·蓝色星原》 (#gameVideo / img[alt="悬浮球"]) and generic/Hypergryph cloud portals.
    let floatingBallStyleInjected = false;
    function ensureFloatingBallStyle() {
        if (floatingBallStyleInjected) return;
        const container = document.head || document.documentElement;
        if (!container || typeof document.createElement !== "function") return;
        const style = document.createElement("style");
        style.textContent =
            'html[data-azp-hide-floating-ball] div:has(> img[alt="悬浮球"]),' +
            " html[data-azp-hide-floating-ball] #gameVideo ~ div:has(svg):not(:has(input, textarea, button))," +
            ' html[data-azp-hide-floating-ball] div:has(> button[aria-label="游戏菜单"]),' +
            " html[data-azp-hide-floating-ball] #game-video ~ div:has(svg):not(:has(input, textarea, button)) {" +
            " visibility: hidden !important; pointer-events: none !important; }";
        container.appendChild(style);
        floatingBallStyleInjected = true;
    }

    function syncFloatingBallVisibility() {
        ensureFloatingBallStyle();
        const shouldHide = hideFloatingBall && (!foreground || lastAutomatedAt >= lastPhysicalPressAt);
        if (document.documentElement && typeof document.documentElement.toggleAttribute === "function") {
            document.documentElement.toggleAttribute("data-azp-hide-floating-ball", shouldHide);
        }
    }

    if (document.readyState === "loading" && typeof document.addEventListener === "function") {
        document.addEventListener("DOMContentLoaded", syncFloatingBallVisibility, {once: true});
    } else {
        syncFloatingBallVisibility();
    }

    window.__azpShellExpect = (x, y, dx = 0, dy = 0, press = false) => {
        lastAutomatedAt = performance.now();
        syncFloatingBallVisibility();
        if (x === undefined) {
            expectedKeys.push(lastAutomatedAt);
            if (expectedKeys.length > 64) expectedKeys.shift();
            return;
        }
        expected.push({x, y, dx, dy, press: !!press, time: lastAutomatedAt, dispatchTimeStamp: null});
        if (expected.length > 64) expected.shift();
    };
    window.__azpShellSetForeground = (value) => {
        foreground = !!value;
        syncFloatingBallVisibility();
    };
    window.__azpShellSetHideFloatingBall = (value) => {
        hideFloatingBall = !!value;
        syncFloatingBallVisibility();
    };

    function findExpected(event, forPress = false) {
        while (expected.length && event.timeStamp - expected[0].time > kExpectTtlMs) expected.shift();
        for (let i = expected.length - 1; i >= 0; i--) {
            const item = expected[i];
            if (
                item.x === event.clientX &&
                item.y === event.clientY &&
                item.dispatchTimeStamp === event.timeStamp &&
                (!forPress || item.press)
            ) {
                return item;
            }
        }
        for (let i = expected.length - 1; i >= 0; i--) {
            const item = expected[i];
            if (
                item.x === event.clientX &&
                item.y === event.clientY &&
                item.dispatchTimeStamp === null &&
                (!forPress || item.press)
            ) {
                item.dispatchTimeStamp = event.timeStamp;
                return item;
            }
        }
        return undefined;
    }

    function consumeExpectedKey(event) {
        while (expectedKeys.length && event.timeStamp - expectedKeys[0] > kExpectTtlMs) expectedKeys.shift();
        if (!expectedKeys.length) return false;
        expectedKeys.shift();
        return true;
    }

    // Physical clicks always pass through; physical hover/wheel events are suppressed while backgrounded
    const kHoverTypes = [
        "mousemove", "mouseover", "mouseout", "mouseenter", "mouseleave", "wheel", "mousewheel",
        "pointermove", "pointerrawupdate", "pointerover", "pointerout", "pointerenter", "pointerleave",
    ];
    const kMoveTypes = new Set(["mousemove", "pointermove", "pointerrawupdate"]);
    const kPressTypes = new Set(["mousedown", "pointerdown"]);
    const kReleaseTypes = new Set(["mouseup", "pointerup"]);
    for (const type of [...kHoverTypes, "mousedown", "pointerdown", "mouseup", "pointerup"]) {
        window.addEventListener(
            type,
            (event) => {
                if (!event.isTrusted) return;
                const isPress = kPressTypes.has(type);
                const entry = findExpected(event, isPress);
                if (isPress) {
                    if (!entry) {
                        lastPhysicalPressAt = performance.now();
                        syncFloatingBallVisibility();
                    }
                    return;
                }
                if (kReleaseTypes.has(type)) {
                    return;
                }

                if (!entry) {
                    if (!foreground) {
                        event.stopImmediatePropagation();
                        if (event.cancelable) event.preventDefault();
                        return;
                    }
                    // Guard against WebView2 pointer-lock cursor-warp spikes (e.g., if unadjustedMovement falls back)
                    if (
                        kMoveTypes.has(type) &&
                        document.pointerLockElement &&
                        (Math.abs(event.movementX) > kMaxPhysicalLockedDelta || Math.abs(event.movementY) > kMaxPhysicalLockedDelta)
                    ) {
                        Object.defineProperties(event, {
                            movementX: {value: 0, configurable: true},
                            movementY: {value: 0, configurable: true},
                        });
                    }
                    return;
                }

                // Apply registered relative camera delta to both pointer and mouse events from the same dispatch
                if (kMoveTypes.has(type) && (entry.dx || entry.dy)) {
                    Object.defineProperties(event, {
                        movementX: {value: entry.dx, configurable: true},
                        movementY: {value: entry.dy, configurable: true},
                    });
                    return;
                }

                // Zero out movementX/Y on non-dragging automated moves so pre-click positioning won't jerk the camera
                if (kMoveTypes.has(type) && !event.buttons) {
                    Object.defineProperties(event, {
                        movementX: {value: 0, configurable: true},
                        movementY: {value: 0, configurable: true},
                    });
                }
            },
            {capture: true, passive: false},
        );
    }

    // Allow pointer lock unless automated input is strictly newer than physical user activity.
    // Force { unadjustedMovement: true } so WebView2 uses Windows Raw Input (WM_INPUT) instead of
    // Chromium's DPI-mismatched MoveCursorToCenter() / SetCursorPos() warp loop (WebView2Feedback #4084).
    // Keep property writable for strict-mode SDKs that re-assign e.requestPointerLock.
    const requestPointerLock = Element.prototype.requestPointerLock;
    Element.prototype.requestPointerLock = function (...args) {
        if (lastAutomatedAt > lastPhysicalPressAt) {
            return Promise.reject(new DOMException("Pointer lock is not available after automated input.", "NotAllowedError"));
        }
        const rawOpts = args[0];
        const hasExplicit = Boolean(rawOpts && typeof rawOpts === "object" && "unadjustedMovement" in rawOpts);
        const opts = hasExplicit
            ? rawOpts
            : {...(rawOpts && typeof rawOpts === "object" ? rawOpts : null), unadjustedMovement: true};
        const fallback = () => {
            try {
                return Promise.resolve(requestPointerLock.apply(this, args));
            } catch (fallbackErr) {
                return Promise.reject(fallbackErr);
            }
        };
        try {
            const result = requestPointerLock.call(this, opts);
            if (result && typeof result.catch === "function") {
                return result.catch((err) => {
                    if (!hasExplicit && err && (err.name === "NotSupportedError" || err.name === "TypeError")) {
                        return fallback();
                    }
                    return Promise.reject(err);
                });
            }
            return Promise.resolve(result);
        } catch (err) {
            if (!hasExplicit && err && (err.name === "NotSupportedError" || err.name === "TypeError")) {
                return fallback();
            }
            return Promise.reject(err);
        }
    };

    function findPrimaryMediaTarget() {
        const playLayer = document.getElementById("gamePlayLayer");
        const welinkVideo = document.getElementById("WelinkGameVideo");
        if (welinkVideo && welinkVideo.readyState >= 2 && !welinkVideo.paused) {
            return playLayer || welinkVideo;
        }
        if (playLayer) {
            const rect = playLayer.getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0) {
                return playLayer;
            }
        }

        let best = null;
        let bestArea = 0;
        for (const el of document.querySelectorAll("video, canvas")) {
            const style = window.getComputedStyle(el);
            if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity) === 0) {
                continue;
            }
            const rect = el.getBoundingClientRect();
            const area = rect.width * rect.height;
            if (area > bestArea) {
                bestArea = area;
                best = el;
            }
        }
        return best;
    }

    // Some cloud SDKs stop forwarding keyboard events after cursor leaves or window blurs until mouseenter fires.
    // Only synthesize mouseenter for automated or backgrounded keydowns so foreground physical play doesn't spam
    // SDK mouseenter -> requestPointerLock() loops; genuine foreground physical keydowns also re-allow pointer lock.
    window.addEventListener(
        "keydown",
        (event) => {
            if (!event.isTrusted) return;
            const automated = consumeExpectedKey(event);
            if (automated || !foreground) {
                const target = findPrimaryMediaTarget();
                if (target) {
                    target.dispatchEvent(new MouseEvent("mouseenter", {view: window}));
                }
                return;
            }
            lastPhysicalPressAt = performance.now();
            syncFloatingBallVisibility();
        },
        true,
    );
})();
