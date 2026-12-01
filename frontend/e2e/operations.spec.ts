import { expect, test, type Page } from "@playwright/test";

/**
 * Phase 3 end-to-end checks through the UI: inventory, supplier registration, production
 * orders, and a purchase order from draft to goods receipt with separation of duties.
 * Each test registers its own organisation, so they don't depend on demo data.
 */

const PASSWORD = "Loom-Shuttle-42!";
const unique = () => Math.random().toString(36).slice(2, 8);

async function registerOrg(page: Page, org: string, email = `admin-${unique()}@example.com`) {
  await page.goto("/register");
  await page.getByLabel("Company name", { exact: true }).fill(org);
  await page.getByLabel("Your name", { exact: true }).fill("Asha Rao");
  await page.getByLabel("Work email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("Confirm password", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Create organisation" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
  return email;
}

async function signIn(page: Page, email: string) {
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

/** The first panel on a detail page: title, actions and status badges. */
const header = (page: Page) => page.locator("main section").first();

/** Set-up through the API with the page's own session (cookie + CSRF), for speed. */
async function api<T = Record<string, unknown>>(page: Page, method: string, path: string, data?: unknown): Promise<T> {
  const csrf = (await page.context().cookies()).find((c) => c.name === "sm_csrf")?.value ?? "";
  const res = await page.request.fetch(`/api/v1${path}`, {
    method,
    data,
    headers: { "X-CSRF-Token": csrf, "Idempotency-Key": `e2e-${unique()}-${unique()}` },
  });
  expect(res.ok(), `${method} ${path}: ${await res.text()}`).toBeTruthy();
  return (await res.json()) as T;
}

async function uom(page: Page, code: string): Promise<string> {
  const uoms = await api<{ id: string; code: string }[]>(page, "GET", "/uoms");
  return uoms.find((u) => u.code === code)!.id;
}

type Ref = { id: string };

test("inventory: warehouse, item, opening stock, low-stock alert and the no-negative-stock rule", async ({ page }) => {
  await registerOrg(page, `Stock Mills ${unique()}`);

  await page.goto("/inventory/warehouses");
  await page.getByRole("button", { name: "New warehouse" }).click();
  let dialog = page.getByRole("dialog", { name: "New warehouse" });
  await dialog.getByLabel("Code", { exact: true }).fill("MAIN");
  await dialog.getByLabel("Name", { exact: true }).fill("Main store");
  await dialog.getByRole("button", { name: "Create warehouse" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("cell", { name: "MAIN", exact: true })).toBeVisible();

  await page.goto("/inventory/items");
  await page.getByRole("button", { name: "New item" }).click();
  dialog = page.getByRole("dialog", { name: "New item" });
  await dialog.getByLabel("SKU", { exact: true }).fill("yrn-e2e");
  await dialog.getByLabel("Name", { exact: true }).fill("Cotton yarn 30s");
  await dialog.getByLabel("Base unit", { exact: true }).selectOption({ label: "kg — Kilogram" });
  await dialog.getByLabel("Standard cost (₹ per base unit)", { exact: true }).fill("250");
  await dialog.getByRole("button", { name: "Create item" }).click();
  await expect(page).toHaveURL(/\/inventory\/items\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { name: "YRN-E2E — Cotton yarn 30s" })).toBeVisible();

  await page.getByRole("button", { name: "Record movement" }).click();
  dialog = page.getByRole("dialog", { name: "Record a stock movement" });
  await dialog.getByLabel("Movement", { exact: true }).selectOption("opening_balance");
  await dialog.getByLabel("Warehouse", { exact: true }).selectOption({ label: "MAIN — Main store" });
  await dialog.getByLabel("Quantity", { exact: true }).fill("120");
  await dialog.getByRole("button", { name: "Post movement" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("cell", { name: "120 kg" })).toBeVisible();

  await page.getByRole("button", { name: "Policy" }).click();
  dialog = page.getByRole("dialog", { name: "Stock policy" });
  await dialog.getByLabel("Warehouse", { exact: true }).selectOption({ label: "MAIN — Main store" });
  await dialog.getByLabel("Reorder level", { exact: true }).fill("150");
  await dialog.getByRole("button", { name: "Save policy" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Low", { exact: true })).toBeVisible();

  await page.goto("/inventory/alerts");
  await expect(page.getByText("YRN-E2E is at or below its reorder level in MAIN")).toBeVisible();
  await expect(page.getByText("Reorder level").first()).toBeVisible();

  // Taking more than is there is refused, and the balance is unchanged.
  await page.goto("/inventory");
  await page.getByRole("button", { name: "Move", exact: true }).first().click();
  dialog = page.getByRole("dialog", { name: "Record a stock movement" });
  await dialog.getByLabel("Movement", { exact: true }).selectOption("issue");
  await dialog.getByLabel("Quantity", { exact: true }).fill("121");
  await dialog.getByRole("button", { name: "Post movement" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Cannot take 121.0000 kg of YRN-E2E from MAIN: 120.0000 kg available.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("cell", { name: "120 kg" })).toBeVisible();
});

test("supplier registration with GSTIN check, catalogue terms and honest reliability figures", async ({ page }) => {
  await registerOrg(page, `Supplier Mills ${unique()}`);
  await api(page, "POST", "/items", { sku: "DYE-E2E", name: "Reactive blue", item_type: "raw_material", base_uom_id: await uom(page, "kg") });

  await page.goto("/suppliers");
  await page.getByRole("button", { name: "Register supplier" }).click();
  const dialog = page.getByRole("dialog", { name: "Register a supplier" });
  await dialog.getByLabel("Code", { exact: true }).fill("RANG");
  await dialog.getByLabel("Name", { exact: true }).fill("Rangsutra Dyes");
  await dialog.getByLabel("GSTIN (optional)", { exact: true }).fill("24AAFCR9012L1Z");
  await dialog.getByRole("button", { name: "Register supplier" }).click();
  await expect(dialog.getByText("Not a valid GSTIN")).toBeVisible();
  await dialog.getByLabel("GSTIN (optional)", { exact: true }).fill("24aafcr9012l1z8");
  await dialog.getByRole("button", { name: "Register supplier" }).click();
  await expect(page).toHaveURL(/\/suppliers\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { name: "Rangsutra Dyes" })).toBeVisible();
  await expect(page.getByText("RANG · GSTIN 24AAFCR9012L1Z8")).toBeVisible();

  await page.getByRole("button", { name: "Add item" }).click();
  const cat = page.getByRole("dialog", { name: /Add an item RANG supplies/ });
  await cat.getByLabel("Item", { exact: true }).selectOption({ label: "DYE-E2E — Reactive blue (kg)" });
  await cat.getByLabel("Price (₹ / base unit)", { exact: true }).fill("560");
  await cat.getByLabel("Minimum order", { exact: true }).fill("25");
  await cat.getByLabel("Lead time (days)", { exact: true }).fill("7");
  await cat.getByLabel(/Preferred supplier/).check();
  await cat.getByRole("button", { name: "Save" }).click();
  await expect(cat).toBeHidden();
  await expect(page.getByRole("cell", { name: /DYE-E2E/ })).toContainText("Preferred");
  await expect(page.getByText("₹560.00")).toBeVisible();
  await expect(page.getByText("Not enough history yet")).toBeVisible();
});

test("production order: BOM, order, release reserves stock, output consumes it", async ({ page }) => {
  await registerOrg(page, `Garment Works ${unique()}`);
  const pcs = await uom(page, "pcs");
  const m = await uom(page, "m");
  const wh = await api<Ref>(page, "POST", "/warehouses", { code: "PLANT", name: "Plant stores" });
  await api(page, "POST", "/items", { sku: "SHIRT-E2E", name: "Poplin shirt", item_type: "finished_good", base_uom_id: pcs });
  const fabric = await api<Ref>(page, "POST", "/items", { sku: "FAB-E2E", name: "Poplin fabric", item_type: "raw_material", base_uom_id: m });
  await api(page, "POST", "/inventory/transactions", { type: "opening_balance", item_id: fabric.id, warehouse_id: wh.id, quantity: "100" });
  await api(page, "POST", "/production/lines", { code: "STITCH", name: "Stitching", capacity_units_per_day: "500" });

  await page.goto("/production/boms");
  await page.getByRole("button", { name: "New BOM" }).click();
  const bom = page.getByRole("dialog", { name: "New bill of materials" });
  await bom.getByLabel("Makes", { exact: true }).selectOption({ label: "SHIRT-E2E — Poplin shirt (pcs)" });
  await bom.getByLabel("Component", { exact: true }).selectOption({ label: "FAB-E2E — Poplin fabric (m)" });
  await bom.getByLabel("Quantity", { exact: true }).fill("1.5");
  await bom.getByLabel("Scrap %", { exact: true }).fill("0");
  await bom.getByRole("button", { name: "Save BOM" }).click();
  await expect(bom).toBeHidden();
  await expect(page.getByText("v1 · active")).toBeVisible();

  await page.goto("/production");
  await page.getByRole("button", { name: "New order" }).click();
  const order = page.getByRole("dialog", { name: "New production order" });
  await order.getByLabel("Product", { exact: true }).selectOption({ label: "SHIRT-E2E — Poplin shirt (pcs)" });
  await order.getByLabel("Line", { exact: true }).selectOption({ label: "STITCH — Stitching" });
  await order.getByLabel("Warehouse", { exact: true }).selectOption({ label: "PLANT — Plant stores" });
  await order.getByLabel("Quantity", { exact: true }).fill("40");
  await order.getByRole("button", { name: "Create order" }).click();
  await expect(page).toHaveURL(/\/production\/orders\/[0-9a-f-]{36}$/);
  await expect(header(page).getByText("Planned", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Release" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Release" }).click();
  await expect(header(page).getByText("Released", { exact: true })).toBeVisible();
  const materials = page.locator("section").filter({ hasText: "Frozen from the BOM" });
  await expect(materials.getByRole("cell", { name: "60 m" })).toBeVisible(); // 40 × 1.5 m reserved in full

  await page.getByRole("button", { name: "Report output" }).click();
  const out = page.getByRole("dialog", { name: /Report output/ });
  await out.getByLabel(/Good units made/).fill("10");
  await out.getByRole("button", { name: "Post output" }).click();
  await expect(out).toBeHidden();
  await expect(header(page).getByText("In progress", { exact: true })).toBeVisible();
  await expect(page.getByText("10 / 40 pcs")).toBeVisible();

  await page.goto("/inventory");
  await expect(page.getByRole("row", { name: /FAB-E2E/ })).toContainText("85 m"); // 100 − 15 backflushed
  await expect(page.getByRole("row", { name: /SHIRT-E2E/ })).toContainText("10 pcs");
});

test("purchase order: buyer drafts, someone else approves, goods are received with a rejection", async ({ page, browser }) => {
  await registerOrg(page, `Buying Mills ${unique()}`);
  const buyerEmail = `buyer-${unique()}@example.com`;
  await api(page, "POST", "/users", { email: buyerEmail, full_name: "Rahul Buyer", role: "procurement_manager", password: PASSWORD });
  await api(page, "POST", "/warehouses", { code: "RAW", name: "Raw store" });
  const yarn = await api<Ref>(page, "POST", "/items", { sku: "YRN-PO", name: "Cotton yarn 40s", item_type: "raw_material", base_uom_id: await uom(page, "kg") });
  const sup = await api<Ref>(page, "POST", "/suppliers", { code: "SPIN", name: "Indravati Spinning" });
  await api(page, "PUT", `/suppliers/${sup.id}/items/${yarn.id}`, { unit_price: "305", lead_time_days: 10 });

  // The buyer drafts and submits.
  const buyer = await browser.newPage();
  await signIn(buyer, buyerEmail);
  await buyer.goto("/procurement/purchase-orders/new");
  await buyer.getByLabel("Supplier", { exact: true }).selectOption({ label: "SPIN — Indravati Spinning" });
  await buyer.getByLabel("Item", { exact: true }).selectOption({ label: "YRN-PO — Cotton yarn 40s" });
  await expect(buyer.getByText(/Catalogue: ₹305.00\/kg/)).toBeVisible();
  await buyer.getByLabel("Quantity", { exact: true }).fill("100");
  await buyer.getByRole("button", { name: "Save draft" }).click();
  await expect(buyer).toHaveURL(/\/procurement\/purchase-orders\/[0-9a-f-]{36}$/);
  const poUrl = buyer.url();
  await expect(buyer.getByText("₹30,500.00").first()).toBeVisible();
  await buyer.getByRole("button", { name: "Submit for approval" }).click();
  await expect(header(buyer).getByText("Awaiting approval", { exact: true })).toBeVisible();
  // Separation of duties: no approve button for the person who raised it.
  await expect(buyer.getByRole("button", { name: "Approve" })).toHaveCount(0);
  await expect(buyer.getByText(/Waiting for approval by someone other than the buyer/)).toBeVisible();

  // The admin approves.
  await page.goto(poUrl);
  await page.getByRole("button", { name: "Approve" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Approve" }).click();
  await expect(header(page).getByText("Approved", { exact: true })).toBeVisible();

  // The buyer records that the order was placed with the supplier.
  await buyer.reload();
  await buyer.getByRole("button", { name: "Mark as ordered" }).click();
  const ordered = buyer.getByRole("dialog", { name: "Mark as ordered?" });
  await expect(ordered).toContainText("StockMind does not contact suppliers");
  await ordered.getByRole("button", { name: "Mark as ordered" }).click();
  await expect(header(buyer).getByText("Ordered", { exact: true })).toBeVisible();
  await buyer.close();

  // Goods arrive: 90 kg accepted, 10 kg rejected.
  await page.reload();
  await page.getByRole("button", { name: "Receive goods" }).click();
  const grn = page.getByRole("dialog", { name: /Receive goods for PO-/ });
  await grn.getByLabel("Into warehouse", { exact: true }).selectOption({ label: "RAW — Raw store" });
  await grn.getByLabel("Accepted YRN-PO", { exact: true }).fill("90");
  await grn.getByLabel("Rejected YRN-PO", { exact: true }).fill("10");
  await grn.getByRole("button", { name: "Post goods receipt" }).click();
  await expect(grn.getByRole("alert")).toContainText("say why goods were rejected");
  await grn.getByLabel("Rejection reason YRN-PO", { exact: true }).fill("Wet cones");
  await grn.getByRole("button", { name: "Post goods receipt" }).click();
  await expect(grn).toBeHidden();
  await expect(header(page).getByText("Partly received", { exact: true })).toBeVisible();
  await expect(page.getByText(/YRN-PO: 90 kg accepted into RAW, 10 rejected \(Wet cones\)/)).toBeVisible();

  await page.goto("/inventory");
  await expect(page.getByRole("row", { name: /YRN-PO/ })).toContainText("90 kg"); // rejected goods never reach stock
  await page.goto("/inventory/movements");
  await expect(page.getByRole("row", { name: /Goods receipt/ })).toContainText("+90 kg");
});
