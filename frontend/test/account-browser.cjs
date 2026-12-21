// Run via scripts/check_account_browser.py. Credentials exist only in this disposable browser.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {url, password} = JSON.parse(readFileSync(0, 'utf8'));

async function check(channel, username) {
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage({viewport:{width:username === 'manager' ? 375 : 1200, height:820}});
    page.setDefaultTimeout(6000);
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('WebAuthn.enable');
    const {authenticatorId} = await cdp.send('WebAuthn.addVirtualAuthenticator', {options:{
      protocol:'ctap2', transport:'internal', hasResidentKey:true, hasUserVerification:true,
      isUserVerified:true, automaticPresenceSimulation:true,
    }});
    const login = async () => {
      await page.fill('[name=username]', username);
      await page.click('#login-submit');
    };
    const pwd = async () => {
      await page.fill('#login-password', password);
      await page.click('#login-submit');
    };
    const enroll = async recovery => {
      await page.click('#security-add-passkey');
      if (recovery) await page.click('dialog[open] [data-methods] button');
      else {
        await page.fill('dialog[open] [data-label] input', password);
        await page.click('dialog[open] [data-submit]');
      }
      await page.click('dialog.account-security-dialog[open] button[type=submit]');
      await page.waitForSelector('dialog[open] pre');
      const codes = (await page.textContent('dialog[open] pre')).trim().split(/\s+/);
      assert.equal(new Set(codes).size, 10);
      const [download] = await Promise.all([page.waitForEvent('download'), page.click('[data-download-codes]')]);
      const content = readFileSync(await download.path(), 'utf8');
      assert(codes.every(code => content.includes(code)));
      await download.delete();
      assert(!await page.isChecked('dialog[open] input[type=checkbox]'));
      await page.check('dialog[open] input[type=checkbox]');
      await page.click('dialog[open] [type=submit]');
      await page.waitForSelector('.account-security-key');
      assert(!await page.isVisible('#security-optional'));
      return codes;
    };
    await page.goto(url+'/login');
    await login();
    await pwd();
    const codes = await enroll(false);
    await cdp.send('WebAuthn.clearCredentials', {authenticatorId});
    await page.locator('[data-logout]:visible').first().click();
    await page.waitForURL(url+'/login');
    await login();
    await page.click('#login-recover');
    await pwd();
    await page.fill('[name=recovery_code]', codes[0]);
    await page.click('#login-submit');
    const replacements = await enroll(true);
    assert(replacements.every(code => !codes.includes(code)));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    console.log(channel, username, 'enrollment and recovery downloads passed');
  } finally { await browser.close(); }
}

(async () => {
  await check('chrome', 'manager');
  await check('msedge', 'finance_manager');
})().catch(error => { console.error(error.message.split('\n')[0]); process.exitCode = 1; });
