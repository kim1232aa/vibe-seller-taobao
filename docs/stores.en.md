---
description: Stores and browsers — what a store is, how to create one (mainland / cross-border platforms), how to pick between Ziniao, Yuehulian and Chrome, and how a store's browser keeps its logins. Ziniao setup and errors have their own page.
---

# Stores & Browsers

A store is Vibe Seller's smallest unit of work: **one shop on one platform**. Each store brings its own browser, its own memory and its own mailbox links — the AI working in store A can't see anything belonging to store B, and it can never share a login across them.

Using Ziniao? Read [Ziniao: Setup & Common Errors](ziniao.en.md) first. Using Yuehulian? Read [Yuehulian: Setup Guide](yuehulian.en.md) first.

> Screenshots in this chapter were taken in the previous UI. Store creation now
> lives in the assistant sidebar (the **+** next to **Current store**), and the
> form adds a **Platforms** picker grouped Mainland China / Cross-border. The
> browser binding, proxy and Ziniao / Yuehulian account steps below still apply.

## What belongs to a store

| What belongs to the store | Notes |
|---|---|
| Browser | A backend (Ziniao, Yuehulian or Chrome) plus a browser profile of its own; logins survive across tasks. A Ziniao / Yuehulian store also gets a Chrome auxiliary browser |
| Store memory | Files that belong to this store alone — operation notes, logistics, product catalog and so on — visible and editable on the **Knowledge** page |
| Linked emails | Mailboxes you've already added, bound to this store under `Settings → Stores → Linked Emails` |
| Ads authorization | Amazon Ads is authorized store by store; one store's authorization is never reused by another |
| Platforms / countries | You pick them when creating the store. Mainland platforms (Taobao, Tmall, Pinduoduo) default to CN; Amazon defaults to US and Noon to AE |

## Creating a store

Click the **+** next to **Current store** at the top of the assistant sidebar.
Type a **Store Name** first — creating or renaming is refused when another
store's name reduces to the same folder slug (for example `Acme` and `acme!`),
so pick a name you can tell apart at a glance. Then tick the store's
**Platforms** (Mainland China: Taobao / Tmall / Pinduoduo; Cross-border:
Amazon / Noon — Taobao is pre-ticked for a new mainland store, with country
CN), choose one option under **Browser Backend**, and hit **Create**.

- "**Chrome**" — no extra software needed. To route it through a proxy, tick "**Use proxy**" and fill "**Proxy Server**" (e.g. `http://127.0.0.1:7890`) and "**Proxy Bypass**" (e.g. `.amazon.com,.google.com`); the hint reads "Route browser traffic through a proxy". A proxy that needs a login is written `http://user:password@host:port`; `socks5://host:port` works too. With no proxy filled in, the browser follows this computer's system proxy.
- "**Ziniao (Browser Backend)**" — bind the Ziniao side in the same form: click "**+**" to open "**Add Ziniao Account**", fill "**Company**", "**Username**" and "**Password**" and save. Then select the account under "**Select Ziniao account...**" — the profiles under that account load on their own ("Loading store profiles...") — and pick the one this store should use under "**Select store profile...**". First time with Ziniao? The admin side has to enable it once — see [Ziniao: Setup & Common Errors](ziniao.en.md).
- "**Yuehulian (Browser Backend)**" — Windows only. Bind it in the same form: click "**+**", fill "**Team name**", "**Sub-account login**" and "**Password**" and save; Vibe Seller signs the client in with it and auto-loads the stores, then pick this store under "**Select a store...**". Yuehulian keeps only one account per machine (the account row has a single "+"; filling it again overwrites). Download, team-account creation, switching accounts and errors: [Yuehulian: Setup Guide](yuehulian.en.md).

![New store form](images/setup_store_en.png)

![Demo: bind a store](images/setup_store_en.gif)

> The screenshots show the previous form (name + browser backend only). The
> current form adds the **Platforms** picker (Mainland China / Cross-border
> groups) and lives in the sidebar; the rest of the fields mean the same.

The Ziniao password is encrypted before it's saved, and only an admin can get it back out through "**Edit Ziniao Account**". Where credentials live, who can see them, and what to do about "The stored password can't be decrypted on this machine…": [Where the credentials are stored](ziniao.en.md#where-the-credentials-are-stored).

From here on, the store's browser opens by itself when the AI runs a task for it — you never have to start it.

## Browsing Taobao and Tmall reports

Select a Taobao or Tmall store in the sidebar and open **More tools → Reports and metrics**. Browse sources and recipe status, search metrics, export CSV or JSON, and check store coverage by date and reporting domain. Select a store to open its ledger.

## Editing and deleting a store

`Settings → Stores` shows one card per store, each with **Edit** and **Delete**.

- **Edit** changes the store name (and the proxy on a Chrome store, plus the
  chosen platforms) and nothing else. The browser backend and the bound Ziniao
  profile are marked "cannot be changed" — to switch backends, create the store
  again. Renaming to a name another store already holds (or one that reduces to
  the same slug) is refused, and renaming is blocked while the store has a live
  browser session or unfinished tasks.
- **Delete** warns: "This will permanently delete store *<your store's name>*.
  Tasks and events will be preserved but unlinked from this store." The "**Also delete local files**" checkbox is off by default: tick it and the store's knowledge files and its browser profile directory go too, which is where its logins live.
- While the store still has tasks running, rename and delete are both refused — the error bar shows the backend's English text ("Cannot rename store with active tasks" / "Cannot delete store with active tasks"), which isn't localized. Let the tasks finish or stop them first.

## Choosing a browser

Which browsers are supported, each one's official download + team account,
how to choose, and the "store browser + auxiliary browser" design are all
collected in the [Browsers](browsers.en.md) chapter:

- [Supported browsers](browsers.en.md#supported-browsers)
- [Which browser backend?](browsers.en.md#which-browser-backend)
- [Store browser and auxiliary browser](store-and-aux-browser.en.md)

## Logins stick around

A store's browser isn't a fresh incognito window every task:

- **Chrome stores** each have a persistent profile: cookies, localStorage and sessions carry across tasks. The first time the AI reaches a seller center that throws a slider or SMS check at you, you log in once by hand in that browser window; after that the AI works with the session already in place.
- **Ziniao stores** keep their logins in the Ziniao profile itself — Vibe Seller asks Ziniao to open that profile, so the one-time manual login happens in Ziniao.
- A Ziniao / Yuehulian store's Chrome auxiliary browser keeps its own persistent profile too — see [Store browser and auxiliary browser](store-and-aux-browser.en.md).

## Running several stores at once

Tasks for different stores run in parallel by default, each in its own browser session; several tasks on one store open side by side in separate tabs. Two cases queue instead: tasks on the **same platform but different countries** (Ziniao has to reopen the session to switch country), and schedules you set to "one store after another". Ziniao adds one hard limit: a machine can be connected to only one Ziniao account at a time — starting a store bound to a second account fails with an error telling you to stop the first store's browser session first. Different Ziniao profiles *under the same account* run in parallel fine. The mechanics and troubleshooting are in [Ziniao concurrency](ziniao-concurrency.md).

Yuehulian is stricter: a machine supports only one Yuehulian account — a second account can't even be added. To switch accounts, delete every Yuehulian store under `Settings → Stores` first, then add the new one. All Yuehulian stores share this single login, so there's no runtime account conflict. See [Yuehulian: one account per machine](yuehulian.en.md#one-account-per-machine).

---

## Ziniao: setup and common errors

Ziniao needs one-time admin setup — the BOSS account enables developer mode and ticks WebDriver login for the sub-account. What to fill in when binding, the two common errors ("无权限通过 webdriver 登录", "检测到您在新终端登录"), the WSL `ziniao_webdriver.bat` step and where the credentials are stored all have their own page:

**[Ziniao: Setup & Common Errors →](ziniao.en.md)**
