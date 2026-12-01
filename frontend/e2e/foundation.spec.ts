import { expect, test, type Page } from "@playwright/test";

/** Phase 2 end-to-end checks: SEC-01 (browser session), roles, settings, audit, route guard. */

const PASSWORD = "Loom-Shuttle-42!";
const unique = () => Math.random().toString(36).slice(2, 8);

async function registerOrg(page: Page, org: string, email: string) {
  await page.goto("/register");
  await page.getByLabel("Company name").fill(org);
  await page.getByLabel("Your name").fill("Asha Rao");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("Confirm password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create organisation" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

async function signIn(page: Page, email: string, password = PASSWORD) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

async function signOut(page: Page) {
  await page.getByRole("button", { name: /Asha Rao|Store Keeper/ }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
}

test("signed-out visitors are sent to sign in, then returned", async ({ page }) => {
  await page.goto("/settings/users");
  await expect(page).toHaveURL(/\/login\?next=%2Fsettings%2Fusers$/);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("register, sign out, sign in and keep the session httpOnly", async ({ page, context }) => {
  const email = `owner-${unique()}@example.com`;
  await registerOrg(page, `Shree Textiles ${unique()}`, email);
  await expect(page.getByRole("heading", { name: "Welcome, Asha" })).toBeVisible();

  const cookies = await context.cookies();
  const byName = Object.fromEntries(cookies.map((c) => [c.name, c]));
  expect(byName.sm_access.httpOnly).toBe(true);
  expect(byName.sm_refresh.httpOnly).toBe(true);
  expect(byName.sm_csrf.httpOnly).toBe(false);
  expect(await page.evaluate(() => document.cookie)).not.toContain("sm_access");

  await signOut(page);
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login/);

  await signIn(page, email, "Wrong-Password-99");
  await expect(page.getByRole("alert").filter({ hasText: "Incorrect email or password" })).toBeVisible();
  await signIn(page, email);
  await expect(page).toHaveURL(/\/dashboard$/);
});

test("an expired access token is refreshed transparently", async ({ page, context }) => {
  await registerOrg(page, `Refresh Mills ${unique()}`, `refresh-${unique()}@example.com`);
  const keep = (await context.cookies()).filter((c) => c.name !== "sm_access");
  await context.clearCookies();
  await context.addCookies(keep);

  await page.goto("/settings/organisation");
  await expect(page.getByRole("heading", { name: "Purchasing" })).toBeVisible();
  expect((await context.cookies()).some((c) => c.name === "sm_access")).toBe(true);
});

test("two tabs refreshing an expired session at once both stay signed in", async ({ page, context }) => {
  await registerOrg(page, `Twin Tabs ${unique()}`, `tabs-${unique()}@example.com`);
  const second = await context.newPage();
  await second.goto("/settings/organisation");
  await expect(second.getByRole("heading", { name: "Purchasing" })).toBeVisible();

  // Expire the access token, then make both tabs hit the API at the same moment.
  for (let round = 0; round < 3; round++) {
    const keep = (await context.cookies()).filter((c) => c.name !== "sm_access");
    await context.clearCookies();
    await context.addCookies(keep);
    await Promise.all([page.goto("/settings/organisation"), second.goto("/settings/organisation")]);
    for (const tab of [page, second]) {
      await expect(tab.getByRole("heading", { name: "Purchasing" })).toBeVisible();
      await expect(tab).toHaveURL(/\/settings\/organisation$/);
    }
  }
  // The session must still be usable afterwards (no family revocation happened).
  await page.goto("/settings/audit");
  await expect(page).toHaveURL(/\/settings\/audit$/);
  await expect(page.getByText("Refresh token reused", { exact: false })).toHaveCount(0);
});

test("admin adds a user; that user sees only what their role allows", async ({ page, browser }) => {
  const staffEmail = `store-${unique()}@example.com`;
  await registerOrg(page, `Role Mills ${unique()}`, `admin-${unique()}@example.com`);

  await page.getByRole("link", { name: "Settings" }).first().click();
  await page.getByRole("link", { name: "Users" }).click();
  await page.getByRole("button", { name: "Add user" }).click();
  const dialog = page.getByRole("dialog", { name: "Add a user" });
  await dialog.getByLabel("Full name").fill("Store Keeper");
  await dialog.getByLabel("Email").fill(staffEmail);
  await dialog.getByLabel("Role").selectOption("inventory_manager");
  await dialog.getByLabel("Initial password").fill(PASSWORD);
  await dialog.getByRole("button", { name: "Add user" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("cell", { name: /Store Keeper/ })).toBeVisible();

  const staff = await browser.newPage();
  await signIn(staff, staffEmail);
  await expect(staff).toHaveURL(/\/dashboard$/);
  await staff.goto("/settings/organisation");
  await expect(staff.getByText("Only administrators can change these policies")).toBeVisible();
  await expect(staff.getByRole("link", { name: "Users" })).toHaveCount(0);
  await expect(staff.getByRole("link", { name: "Audit log" })).toHaveCount(0);
  await staff.goto("/settings/users");
  await expect(staff.getByText("Only administrators can manage users.")).toBeVisible();
  await staff.close();
});

test("policy changes are saved and appear in the audit log", async ({ page }) => {
  await registerOrg(page, `Policy Mills ${unique()}`, `policy-${unique()}@example.com`);
  await page.goto("/settings/organisation");
  const fence = page.getByLabel("Firm planning window (days)");
  await fence.fill("21");
  await page.getByRole("button", { name: "Save policies" }).click();
  await expect(page.getByText("Policies saved.")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Firm planning window (days)")).toHaveValue("21");

  await page.getByRole("link", { name: "Audit log" }).click();
  const row = page.getByRole("row", { name: /Policies changed/ });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Show changes" }).click();
  await expect(page.getByText("firm_fence_days")).toBeVisible();
});

test("later-phase modules explain what's coming instead of showing sample data", async ({ page }) => {
  await registerOrg(page, `Roadmap Mills ${unique()}`, `roadmap-${unique()}@example.com`);
  await page.getByRole("link", { name: /Digital Twin/ }).click();
  await expect(page.getByRole("heading", { name: "Digital Twin" })).toBeVisible();
  await expect(page.getByText("Built in Phase 5")).toBeVisible();
});
