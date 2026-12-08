/**
 * cropAnalysisService — the single entry point for crop-disease analysis.
 *
 * Exactly one classifier is user-facing: `rice-disease-warmstart-v1`
 * (15 classes, 94.40% validation accuracy, ONNX SHA-256 below). There is no
 * model parameter and no fallback to the six-class or v3-exp20 checkpoints.
 *
 * Two execution methods are preserved behind one function:
 *
 *   localhost  prefer the local FastAPI backend when its status confirms the
 *              exact warmstart model and threshold; otherwise the browser
 *              ONNX Runtime Web path.
 *   hosted     keep browser inference; the backend is used only after its
 *              status confirms the same warmstart model.
 *
 * Both paths share the manifest's class order, preprocessing, 0.60
 * uncertainty threshold and ONNX weights. An uncertain result is returned
 * as-is and never re-run to fish for a more confident label.
 */

const DEFAULT_API_BASE_URL = "https://krisiveda-ml-api.onrender.com";
const configuredApiBaseUrl = import.meta.env.VITE_KRISIVEDA_ML_API_URL?.trim();
const isLoopbackUrl =
    /^https?:\/\/(127\.0\.0\.1|localhost)(?::\d+)?(?:\/|$)/i.test(
        configuredApiBaseUrl || "",
    );
const API_BASE_URL = (
    import.meta.env.PROD && isLoopbackUrl
        ? DEFAULT_API_BASE_URL
        : configuredApiBaseUrl || DEFAULT_API_BASE_URL
).replace(/\/+$/, "");
// Vite proxies only development V2 requests to the separate local backend.
// Production retains the existing API URL and loopback safety guard.
const V2_API_BASE_URL = import.meta.env.DEV
    ? `${import.meta.env.BASE_URL}api`
    : API_BASE_URL;
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
// A stalled connection must surface as an error, never as an endless spinner.
const STATUS_TIMEOUT_MS = 6000;
const PREDICT_TIMEOUT_MS = 20000;

/** The one user-facing classifier. */
export const CROP_MODEL_VERSION = "rice-disease-warmstart-v1";
export const CROP_MODEL_CLASSES = 15;
export const CROP_MODEL_THRESHOLD = 0.6;
/** Must equal public/models/<version>/manifest.json (and the backend). */
export const CROP_MODEL_SHA256 =
    "5593156d6da4c35132248e1aafcce6b8294e8cdf66f4255ca91db5d95c8fa12a";

async function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } finally {
        clearTimeout(timer);
    }
}
export const SUPPORTED_IMAGE_TYPES = new Set([
    "image/jpeg",
    "image/png",
    "image/webp",
]);

export async function getDiseaseV2Status() {
    try {
        const response = await fetchWithTimeout(
            `${V2_API_BASE_URL}/disease/v2/status`,
            { headers: { Accept: "application/json" } },
            STATUS_TIMEOUT_MS,
        );
        if (!response.ok)
            return { available: false, reason: `api-${response.status}` };
        const result = await response.json();
        if (
            typeof result?.available === "boolean" &&
            typeof result.classes === "number"
        ) {
            return result;
        }
        return { available: false, reason: "invalid-response" };
    } catch {
        return { available: false, reason: "not-connected" };
    }
}

/**
 * True only for a backend that reports the exact warmstart model.
 * Anything else (6 classes, v3-exp20, unknown version, other threshold)
 * is rejected so an older checkpoint can never answer a user request.
 */
export function isWarmstartBackendStatus(status) {
    return (
        status?.available === true &&
        status.model_version === CROP_MODEL_VERSION &&
        status.classes === CROP_MODEL_CLASSES &&
        status.threshold === CROP_MODEL_THRESHOLD
    );
}

function isPrediction(result) {
    return (
        ["ok", "uncertain"].includes(result?.status) &&
        typeof result.confidence === "number" &&
        Array.isArray(result.top_predictions)
    );
}

function hasForeignModel(result) {
    if (typeof result?.model_version === "string") {
        return result.model_version !== CROP_MODEL_VERSION;
    }
    return false;
}

export function validateCropImageFile(file) {
    if (!file) return "no-image";
    if (!SUPPORTED_IMAGE_TYPES.has(file.type)) return "unsupported-file-type";
    if (file.size > MAX_IMAGE_BYTES) return "file-too-large";
    return null;
}

async function analyzeInBrowser(file) {
    try {
        const { analyzeBrowserCropImage } = await import(
            "./browserDiseaseService"
        );
        const result = await analyzeBrowserCropImage(file);
        // The browser service already checks the manifest, metadata and
        // class mapping; this is a final guard on the returned version.
        if (hasForeignModel(result)) {
            return { status: "error", reason: "model-mismatch" };
        }
        return result;
    } catch {
        return { status: "error", reason: "browser-model-unavailable" };
    }
}

async function analyzeWithBackend(file) {
    const formData = new FormData();
    formData.append("file", file);

    let response;
    try {
        response = await fetchWithTimeout(
            `${V2_API_BASE_URL}/disease/v2/predict`,
            { method: "POST", body: formData },
            PREDICT_TIMEOUT_MS,
        );
    } catch (error) {
        // A timed-out prediction produced no result; never present it as one.
        if (error?.name === "AbortError")
            return { status: "error", reason: "timeout" };
        return { status: "not_connected" };
    }

    if (!response.ok) {
        if (response.status === 503) {
            return { status: "not_connected" };
        }
        if (response.status === 415) {
            return { status: "error", reason: "unsupported-file-type" };
        }
        if (response.status === 422) {
            return { status: "error", reason: "invalid-image" };
        }
        if (response.status === 413) {
            return { status: "error", reason: "file-too-large" };
        }
        return {
            status: "error",
            reason: `api-${response.status}`,
        };
    }

    try {
        const result = await response.json();
        if (isPrediction(result)) {
            if (hasForeignModel(result)) {
                return { status: "error", reason: "model-mismatch" };
            }
            return result;
        }
    } catch {
        // The caller receives an explicit error state below.
    }
    return { status: "error", reason: "invalid-response" };
}

/** True when the browser path produced no usable result. */
function browserFailed(result) {
    return !isPrediction(result);
}

/**
 * Analyse one crop photo with the single warmstart classifier.
 *
 * @param {File} file image selected, captured or pasted by the user
 * @returns {Promise<object>} ok/uncertain prediction or an explicit error
 */
export async function analyzeCropImage(file) {
    const invalidReason = validateCropImageFile(file);
    if (invalidReason) return { status: "error", reason: invalidReason };
    // KRISIVEDA_V3_BROWSER_STAGE_BEGIN
    // Production and browser preview always use the frozen V3 ONNX.
    // The explicitly enabled localhost Python path stays available for comparison.
    if (import.meta.env.PROD || import.meta.env.VITE_KRISIVEDA_BROWSER_V3_TEST === "1" ||
        import.meta.env.VITE_KRISIVEDA_LOCAL_V3 !== "1" ||
        !["localhost", "127.0.0.1"].includes(window.location.hostname)) {
        try {
            const { analyzeV3BrowserStage } = await import("./v3BrowserStage.js");
            return await analyzeV3BrowserStage(file);
        } catch (error) {
            console.error("V3 browser stage failed", error);
            return { status: "error", reason: "browser-v3-stage-failed", message: "Browser V3 could not run. Please retry." };
        }
    }
    // KRISIVEDA_V3_BROWSER_STAGE_END
    // KRISIVEDA_V3_LOCAL_TEST_BEGIN
    if (import.meta.env.DEV && import.meta.env.VITE_KRISIVEDA_LOCAL_V3 === "1" &&
        ["localhost", "127.0.0.1"].includes(window.location.hostname)) {
        const form = new FormData();
        form.append("file", file);
        try {
            const response = await fetchWithTimeout(
                "http://127.0.0.1:8001/disease/v3/predict",
                { method: "POST", body: form }, 60000,
            );
            if (!response.ok) return { status: "error", reason: `api-${response.status}` };
            const result = await response.json();
            if (!isPrediction(result) || result.model_version !== "rice-disease-v3-large-320-experimental" || result.classes_total !== 23) {
                return { status: "error", reason: "model-mismatch" };
            }
            return result;
        } catch (error) {
            // No fallback to Warmstart in explicit V3 mode.
            return { status: "error", reason: error?.name === "AbortError" ? "timeout" : "v3-local-unavailable" };
        }
    }
    // KRISIVEDA_V3_LOCAL_TEST_END


    if (import.meta.env.DEV) {
        // Localhost: use the verified local backend when it serves warmstart;
        // otherwise keep the existing browser implementation.
        const status = await getDiseaseV2Status();
        if (!isWarmstartBackendStatus(status)) {
            return analyzeInBrowser(file);
        }
        const backend = await analyzeWithBackend(file);
        if (
            backend.status === "not_connected" ||
            backend.reason === "model-mismatch"
        ) {
            return analyzeInBrowser(file);
        }
        return backend;
    }

    // Hosted: preserve browser inference. Backend fallback only when its
    // status confirms the exact same warmstart model.
    const browser = await analyzeInBrowser(file);
    if (!browserFailed(browser)) return browser;

    const status = await getDiseaseV2Status();
    if (!isWarmstartBackendStatus(status)) return browser;

    const backend = await analyzeWithBackend(file);
    return isPrediction(backend) ? backend : browser;
}
