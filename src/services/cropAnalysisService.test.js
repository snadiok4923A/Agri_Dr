import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const source = await readFile(
    new URL("./cropAnalysisService.js", import.meta.url),
    "utf8",
);
const hostedApi = "https://krisiveda-ml-api.onrender.com";
let importId = 0;

async function loadService(overrides = {}) {
    const env = {
        DEV: true,
        PROD: false,
        BASE_URL: "/Agri_Dr/",
        VITE_KRISIVEDA_ML_API_URL: "http://127.0.0.1:8000",
        ...overrides,
    };
    const code = source.replaceAll("import.meta.env", JSON.stringify(env));
    return import(
        `data:text/javascript;base64,${Buffer.from(code).toString("base64")}#${++importId}`
    );
}

const readyStatus = {
    available: true,
    classes: 15,
    model_version: "rice-disease-warmstart-v1",
    threshold: 0.6,
    production: false,
};
const prediction = {
    status: "uncertain",
    confidence: 0.4,
    top_predictions: [],
    model_version: "rice-disease-warmstart-v1",
};
const image = () =>
    new File(["test image"], "leaf.png", { type: "image/png" });
const urls = (fetch) => fetch.mock.calls.map((call) => call.arguments[0]);

test("the service exposes exactly one model identity", async () => {
    const service = await loadService();
    assert.equal(service.CROP_MODEL_VERSION, "rice-disease-warmstart-v1");
    assert.equal(service.CROP_MODEL_CLASSES, 15);
    assert.equal(service.CROP_MODEL_THRESHOLD, 0.6);
    assert.equal(
        service.CROP_MODEL_SHA256,
        "5593156d6da4c35132248e1aafcce6b8294e8cdf66f4255ca91db5d95c8fa12a",
    );
    // There is no model-selection parameter left in the public API.
    assert.equal(service.analyzeCropImage.length, 1);
});

test("isWarmstartBackendStatus accepts only the exact warmstart model", async () => {
    const service = await loadService();
    assert.equal(service.isWarmstartBackendStatus(readyStatus), true);
    for (const status of [
        null,
        {},
        { ...readyStatus, available: false },
        { ...readyStatus, classes: 6 },
        { ...readyStatus, model_version: "rice-disease-15class-v3-exp20" },
        { ...readyStatus, model_version: undefined },
        { ...readyStatus, threshold: 0.7 },
        { ...readyStatus, available: "true" },
    ]) {
        assert.equal(service.isWarmstartBackendStatus(status), false);
    }
});

test("development V2 status uses the proxy and preserves the backend fields", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async () =>
        Response.json(readyStatus),
    );
    const service = await loadService();
    assert.deepEqual(await service.getDiseaseV2Status(), readyStatus);
    assert.equal(
        fetch.mock.calls[0].arguments[0],
        "/Agri_Dr/api/disease/v2/status",
    );
    assert.deepEqual(fetch.mock.calls[0].arguments[1].headers, {
        Accept: "application/json",
    });
});

for (const payload of [
    null,
    {},
    { available: "true", classes: 15 },
    { available: true, classes: "15" },
]) {
    test(`invalid V2 status fails closed: ${JSON.stringify(payload)}`, async (t) => {
        t.mock.method(globalThis, "fetch", async () => Response.json(payload));
        const service = await loadService();
        assert.deepEqual(await service.getDiseaseV2Status(), {
            available: false,
            reason: "invalid-response",
        });
    });
}

for (const status of [404, 500, 503]) {
    test(`V2 status HTTP ${status} fails closed`, async (t) => {
        t.mock.method(
            globalThis,
            "fetch",
            async () => new Response(null, { status }),
        );
        const service = await loadService();
        assert.deepEqual(await service.getDiseaseV2Status(), {
            available: false,
            reason: `api-${status}`,
        });
    });
}

test("V2 network and JSON failures keep the model unavailable", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async () => {
        throw new TypeError("Failed to fetch");
    });
    const service = await loadService();
    assert.equal((await service.getDiseaseV2Status()).available, false);
    fetch.mock.mockImplementation(async () => new Response("not JSON"));
    assert.equal((await service.getDiseaseV2Status()).available, false);
});

test("localhost uses the warmstart backend when its status confirms it", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async (url) =>
        String(url).endsWith("/status")
            ? Response.json(readyStatus)
            : Response.json(prediction),
    );
    const service = await loadService();
    assert.deepEqual(await service.analyzeCropImage(image()), prediction);
    assert.deepEqual(urls(fetch), [
        "/Agri_Dr/api/disease/v2/status",
        "/Agri_Dr/api/disease/v2/predict",
    ]);
    // The six-class endpoint is never called.
    assert.ok(
        urls(fetch).every((url) => !url.endsWith("/disease/predict")),
    );
    for (const call of fetch.mock.calls) {
        if (call.arguments[1]?.method !== "POST") continue;
        assert.equal(call.arguments[1].body.get("file").name, "leaf.png");
    }
});

for (const [name, status] of [
    ["six-class backend", { available: true, classes: 6, threshold: 0.6 }],
    [
        "older 15-class checkpoint",
        {
            available: true,
            classes: 15,
            model_version: "rice-disease-15class-v3-exp20",
            threshold: 0.6,
        },
    ],
    ["different threshold", { ...readyStatus, threshold: 0.5 }],
    ["unavailable backend", { available: false, classes: 15 }],
]) {
    test(`localhost falls back to the browser, never V1, for ${name}`, async (t) => {
        const fetch = t.mock.method(globalThis, "fetch", async () =>
            Response.json(status),
        );
        const service = await loadService();
        const result = await service.analyzeCropImage(image());
        // The browser module cannot be loaded from a data: URL in this test,
        // so the browser path reports its own explicit error.
        assert.deepEqual(result, {
            status: "error",
            reason: "browser-model-unavailable",
        });
        assert.deepEqual(urls(fetch), ["/Agri_Dr/api/disease/v2/status"]);
        assert.ok(
            urls(fetch).every((url) => !url.endsWith("/disease/predict")),
        );
    });
}

test("a backend that returns a different model is rejected, not displayed", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async (url) =>
        String(url).endsWith("/status")
            ? Response.json(readyStatus)
            : Response.json({
                  ...prediction,
                  model_version: "rice-disease-15class-v3-exp20",
              }),
    );
    const service = await loadService();
    const result = await service.analyzeCropImage(image());
    assert.deepEqual(result, {
        status: "error",
        reason: "browser-model-unavailable",
    });
    assert.ok(urls(fetch).every((url) => !url.endsWith("/disease/predict")));
});

test("a 503 prediction falls back to the browser path", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async (url) =>
        String(url).endsWith("/status")
            ? Response.json(readyStatus)
            : new Response(null, { status: 503 }),
    );
    const service = await loadService();
    assert.deepEqual(await service.analyzeCropImage(image()), {
        status: "error",
        reason: "browser-model-unavailable",
    });
    assert.ok(urls(fetch).every((url) => !url.endsWith("/disease/predict")));
});

test("production keeps browser inference and uses the backend only when verified", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async (url) =>
        String(url).endsWith("/status")
            ? Response.json(readyStatus)
            : Response.json(prediction),
    );
    const service = await loadService({
        DEV: false,
        PROD: true,
        VITE_KRISIVEDA_ML_API_URL: undefined,
    });
    const result = await service.analyzeCropImage(image());
    // Browser import fails in Node; the verified hosted backend answers.
    assert.deepEqual(result, prediction);
    assert.deepEqual(urls(fetch), [
        `${hostedApi}/disease/v2/status`,
        `${hostedApi}/disease/v2/predict`,
    ]);
    assert.ok(urls(fetch).every((url) => !url.endsWith("/disease/predict")));
});

test("production does not contact the backend when its status is not warmstart", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async () =>
        Response.json({ ...readyStatus, classes: 6 }),
    );
    const service = await loadService({
        DEV: false,
        PROD: true,
        VITE_KRISIVEDA_ML_API_URL: undefined,
    });
    assert.deepEqual(await service.analyzeCropImage(image()), {
        status: "error",
        reason: "browser-model-unavailable",
    });
    assert.deepEqual(urls(fetch), [`${hostedApi}/disease/v2/status`]);
});

test("production applies the loopback guard instead of calling localhost", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async () =>
        Response.json({ ...readyStatus, available: false }),
    );
    const service = await loadService({
        DEV: false,
        PROD: true,
        VITE_KRISIVEDA_ML_API_URL: "http://127.0.0.1:8000",
    });
    await service.analyzeCropImage(image());
    assert.deepEqual(urls(fetch), [`${hostedApi}/disease/v2/status`]);
});

test("a prediction aborted by the request timeout surfaces as timeout", async (t) => {
    const service = await loadService();
    t.mock.method(globalThis, "fetch", (url, options = {}) => {
        if (String(url).endsWith("/status"))
            return Promise.resolve(Response.json(readyStatus));
        // The service always supplies an aborted-on-timeout signal.
        assert.ok(options.signal instanceof AbortSignal);
        return Promise.reject(
            Object.assign(new Error("aborted"), { name: "AbortError" }),
        );
    });
    assert.deepEqual(await service.analyzeCropImage(image()), {
        status: "error",
        reason: "timeout",
    });
});

test("image safety checks reject missing, unsupported, and oversized uploads without a request", async (t) => {
    const fetch = t.mock.method(globalThis, "fetch");
    const service = await loadService();
    assert.deepEqual(await service.analyzeCropImage(null), {
        status: "error",
        reason: "no-image",
    });
    assert.deepEqual(
        await service.analyzeCropImage(
            new File(["text"], "leaf.txt", { type: "text/plain" }),
        ),
        { status: "error", reason: "unsupported-file-type" },
    );
    assert.deepEqual(
        await service.analyzeCropImage({
            type: "image/png",
            size: 10 * 1024 * 1024 + 1,
        }),
        { status: "error", reason: "file-too-large" },
    );
    assert.equal(fetch.mock.callCount(), 0);
});

test("an uncertain result is returned as-is, without a second inference", async (t) => {
    const uncertain = { ...prediction, status: "uncertain", confidence: 0.42 };
    const fetch = t.mock.method(globalThis, "fetch", async (url) =>
        String(url).endsWith("/status")
            ? Response.json(readyStatus)
            : Response.json(uncertain),
    );
    const service = await loadService();
    assert.deepEqual(await service.analyzeCropImage(image()), uncertain);
    assert.equal(
        urls(fetch).filter((url) => url.endsWith("/predict")).length,
        1,
    );
});
