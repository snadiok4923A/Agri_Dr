import { test, expect } from "@playwright/test";

const BASE = process.env.BASE_URL || "http://localhost:5173";
const STATUS_PATH = "/Agri_Dr/api/disease/v2/status";
const PREDICT_PATH = "/Agri_Dr/api/disease/v2/predict";
const MODEL_VERSION = "rice-disease-warmstart-v1";
const readyStatus = {
    available: true,
    classes: 15,
    model_version: MODEL_VERSION,
    threshold: 0.6,
    production: false,
};
const leaf = {
    name: "leaf.png",
    mimeType: "image/png",
    buffer: Buffer.from(
        "iVBORw0KGgoAAAANSUhEUgAAAOAAAADgCAIAAACVT/22AAACbklEQVR4nO3SMQHAIADAMJguRCAM0XPAS49EQY/OfdaAqu91ANwYlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyhpBiXNoKQZlDSDkmZQ0gxKmkFJMyij7AfnywLYQHvs/wAAAABJRU5ErkJggg==",
        "base64",
    ),
};

// Use the application's public guest-browsing path; no session or backend model changes.
test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
        localStorage.setItem("krisiveda.guest", "1");
        localStorage.setItem("krisiveda-lang", "en");
    });
});

/** Force the browser path to fail fast when a test expects no backend. */
async function failBrowserAssets(page) {
    await page.route("**/models/rice-disease-warmstart-v1/**", (route) =>
        route.abort("failed"),
    );
}

async function openPreview(page) {
    await page.goto(BASE + "/Agri_Dr/");
    await page
        .locator('input[type="file"][accept="image/*"]')
        .setInputFiles(leaf);
    await expect(page.getByRole("button", { name: "Analyze" })).toBeVisible();
    // The single-model design exposes no Analysis model selector.
    await expect(
        page.getByRole("combobox", { name: "Analysis model" }),
    ).toHaveCount(0);
}

async function analyze(page) {
    await page.getByRole("button", { name: "Analyze", exact: true }).click();
}

test("ready warmstart backend is used automatically with no model selector", async ({
    page,
}) => {
    await page.route("**" + STATUS_PATH, (route) =>
        route.fulfill({ json: readyStatus }),
    );
    await page.route("**" + PREDICT_PATH, (route) =>
        route.fulfill({
            json: {
                status: "uncertain",
                confidence: 0.4,
                top_predictions: [],
                model_version: MODEL_VERSION,
                classes_total: 15,
                threshold: 0.6,
            },
        }),
    );
    await openPreview(page);

    const requestPromise = page.waitForRequest((request) =>
        request.url().endsWith(PREDICT_PATH),
    );
    await analyze(page);
    const request = await requestPromise;

    expect(request.method()).toBe("POST");
    expect(request.headers()["content-type"]).toContain("multipart/form-data");
    expect(request.postDataBuffer().toString()).toContain('filename="leaf.png"');
    await expect(
        page.getByText("Model version: " + MODEL_VERSION),
    ).toBeVisible();
});

test("a non-warmstart backend never receives the image", async ({ page }) => {
    await page.route("**" + STATUS_PATH, (route) =>
        route.fulfill({ json: { ...readyStatus, classes: 6 } }),
    );
    await failBrowserAssets(page);

    let backendPredictions = 0;
    let sixClassCalls = 0;
    page.on("request", (request) => {
        if (request.url().includes("/disease/v2/predict")) backendPredictions += 1;
        if (request.url().endsWith("/disease/predict")) sixClassCalls += 1;
    });

    await openPreview(page);
    await analyze(page);
    await expect(
        page.getByText("Browser model files could not be reached. Please retry."),
    ).toBeVisible();
    expect(backendPredictions).toBe(0);
    expect(sixClassCalls).toBe(0);
});

for (const [name, response] of [
    ["unavailable backend", { available: false, classes: 15 }],
    ["wrong class count", { available: true, classes: 6 }],
    ["older checkpoint", { ...readyStatus, model_version: "rice-disease-15class-v3-exp20" }],
    ["different threshold", { ...readyStatus, threshold: 0.5 }],
    ["string class count", { available: true, classes: "15" }],
    ["missing availability fields", {}],
    ["null response", null],
]) {
    test(`keeps browser inference and no six-class call for ${name}`, async ({
        page,
    }) => {
        await page.route("**" + STATUS_PATH, (route) =>
            route.fulfill({
                contentType: "application/json",
                body: JSON.stringify(response),
            }),
        );
        await failBrowserAssets(page);
        let sixClassCalls = 0;
        page.on("request", (request) => {
            if (request.url().endsWith("/disease/predict")) sixClassCalls += 1;
        });
        await openPreview(page);
        await analyze(page);
        await expect(
            page.getByText("Browser model files could not be reached. Please retry."),
        ).toBeVisible();
        expect(sixClassCalls).toBe(0);
    });
}

for (const failure of ["http", "network", "json"]) {
    test(`falls back to the browser after a ${failure} status failure`, async ({
        page,
    }) => {
        await page.route("**" + STATUS_PATH, (route) => {
            if (failure === "network") return route.abort("failed");
            return route.fulfill({
                status: failure === "http" ? 503 : 200,
                body: "not JSON",
            });
        });
        await failBrowserAssets(page);
        await openPreview(page);
        await analyze(page);
        await expect(
            page.getByText("Browser model files could not be reached. Please retry."),
        ).toBeVisible();
    });
}

test("a backend that returns a different model version is not displayed", async ({
    page,
}) => {
    await page.route("**" + STATUS_PATH, (route) =>
        route.fulfill({ json: readyStatus }),
    );
    await page.route("**" + PREDICT_PATH, (route) =>
        route.fulfill({
            json: {
                status: "ok",
                confidence: 0.99,
                top_predictions: [],
                model_version: "rice-disease-15class-v3-exp20",
                classes_total: 15,
                threshold: 0.6,
            },
        }),
    );
    await failBrowserAssets(page);
    await openPreview(page);
    await analyze(page);
    await expect(
        page.getByText("Model version: rice-disease-15class-v3-exp20"),
    ).toHaveCount(0);
    await expect(
        page.getByText("Browser model files could not be reached. Please retry."),
    ).toBeVisible();
});

test("an uncertain result is shown once and never re-inferred", async ({
    page,
}) => {
    await page.route("**" + STATUS_PATH, (route) =>
        route.fulfill({ json: readyStatus }),
    );
    let predictions = 0;
    await page.route("**" + PREDICT_PATH, (route) => {
        predictions += 1;
        return route.fulfill({
            json: {
                status: "uncertain",
                confidence: 0.42,
                top_predictions: [
                    {
                        class_id: "leaf_blast",
                        display_name: "Leaf blast",
                        disease: "Leaf blast",
                        category: "disease",
                        confidence: 0.42,
                    },
                ],
                model_version: MODEL_VERSION,
                classes_total: 15,
                threshold: 0.6,
            },
        });
    });
    await openPreview(page);
    await analyze(page);
    await expect(
        page.getByText("Uncertain prediction", { exact: false }),
    ).toBeVisible();
    await page.waitForTimeout(500);
    expect(predictions).toBe(1);
});

test("live local warmstart backend is detected through the development proxy", async ({
    page,
}) => {
    test.skip(
        process.env.KRISIVEDA_TEST_LIVE_V2 !== "1",
        "Opt in when the local warmstart backend is running on port 8000",
    );
    await openPreview(page);
    const responsePromise = page.waitForResponse((response) =>
        response.url().endsWith(STATUS_PATH),
    );
    await analyze(page);
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    expect(await response.json()).toMatchObject(readyStatus);
    await expect(
        page.getByText("Model version: " + MODEL_VERSION),
    ).toBeVisible({ timeout: 20_000 });
});
