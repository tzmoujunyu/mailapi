// Run via scripts/check_account_browser.py. Credentials exist only in this disposable browser.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {execFileSync} = require('node:child_process');
const {url, password, python} = JSON.parse(readFileSync(0, 'utf8'));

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
    const authenticator = username === 'otp_manager';
    const voluntary = username === 'user';
    const enroll = async recovery => {
      await page.waitForSelector(voluntary ? '#security-add-passkey' : '#security-steps');
      assert.equal(await page.isVisible('.account-settings-nav'), voluntary);
      assert(!await page.isVisible('#profile-edit'));
      assert.equal(await page.locator('.account-page').getAttribute('data-limited'), voluntary ? '' : recovery ? 'recovery' : 'setup');
      await page.click(authenticator ? '#security-add-totp' : '#security-add-passkey');
      if (recovery) await page.click('dialog[open] [data-methods] button');
      else {
        await page.fill('dialog[open] [data-label] input', password);
        await page.click('dialog[open] [data-submit]');
      }
      if (authenticator) {
        const setup = await page.textContent('dialog.account-security-dialog[open] code');
        const otp = execFileSync(python, ['-c', 'import sys,pyotp; print(pyotp.TOTP(sys.stdin.read()).now())'],
          {input:setup,encoding:'utf8'}).trim();
        await page.fill('dialog.account-security-dialog[open] input[name=code]', otp);
      }
      // Hold a background response from the old session until the codes are on screen.
      let reply;
      if (voluntary) {
        const pending = new Promise(resolve => { reply = resolve; });
        await page.route('**/api/finance/notifications?page=1', async route => {
          await pending;
          await route.fulfill({status:401,json:{detail:'expired'}});
        }, {times:1});
        await Promise.all([
          page.waitForRequest(url+'/api/finance/notifications?page=1'),
          page.evaluate(() => { window.dispatchEvent(new Event('focus')); }),
        ]);
      }
      await page.click('dialog.account-security-dialog[open] button[type=submit]');
      await page.waitForSelector('dialog[open] pre');
      const codes = (await page.textContent('dialog[open] pre')).trim().split(/\s+/);
      assert.equal(new Set(codes).size, 10);
      if (voluntary) {
        const stale = page.waitForResponse(url+'/api/finance/notifications?page=1');
        reply();
        assert.equal((await stale).status(),401);
        await page.keyboard.press('Escape');
        await page.click('dialog[open] button[type=submit]');
        assert.equal(await page.locator('dialog[open] pre').count(),1);
      }
      if (recovery) {
        await page.evaluate(() => window.SiteLanguage.set('en'));
        assert(!/\p{Script=Han}/u.test(await page.innerText('dialog[open]')), 'Untranslated recovery instructions');
      }
      const [download] = await Promise.all([page.waitForEvent('download'), page.click('[data-download-codes]')]);
      const content = readFileSync(await download.path(), 'utf8');
      assert(codes.every(code => content.includes(code)));
      assert(content.includes(recovery ? 'MILVLG recovery codes' : 'MILVLG 账户恢复码'));
      await download.delete();
      assert(!await page.isChecked('dialog[open] input[type=checkbox]'));
      await page.check('dialog[open] input[type=checkbox]');
      if (!voluntary) await page.waitForFunction(label => document.querySelector('.security-progress [aria-current]')?.textContent === label, recovery ? 'Done' : '完成');
      await page.click('dialog[open] [type=submit]');
      await page.waitForSelector(authenticator ? '#security-remove-totp' : '.account-security-key');
      assert.equal(await page.isVisible('#security-optional'),voluntary);
      return codes;
    };
    await page.goto(url+'/login');
    await login();
    await pwd();
    if (username === 'initial') {
      await page.waitForSelector('.site-password[open] [data-initial-password]');
      await page.waitForSelector('#security-change-initial');
      assert(!await page.isVisible('#security-methods'));
      assert(!await page.isVisible('.account-settings-nav'));
      console.log(channel, 'initial password takes precedence');
      return;
    }
    if (voluntary) {
      await page.waitForURL(location => location.pathname !== '/login');
      await page.goto(url+'/account#security', {waitUntil:'networkidle'});
      await enroll(false);
      console.log(channel, 'voluntary enrollment preserved codes across a delayed 401');
      return;
    }
    const codes = await enroll(false);
    await cdp.send('WebAuthn.clearCredentials', {authenticatorId});
    await page.locator('[data-logout]:visible').first().click();
    await page.waitForURL(url+'/login');
    await login();
    if (authenticator) await pwd();
    await page.click('#login-recover');
    if (!authenticator) await pwd();
    await page.fill('[name=recovery_code]', codes[0]);
    await page.click('#login-submit');
    const replacements = await enroll(true);
    assert(replacements.every(code => !codes.includes(code)));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.click('.account-settings-nav a[href$=finance]');
    await page.click('#profile-edit');
    await page.fill('#profile-student','1234');
    await page.evaluate(() => window.SiteLanguage.set('zh-CN'));
    assert.equal(await page.inputValue('#profile-student'),'1234');
    assert.equal(await page.textContent('#profile-bank-view'),'未填写');
    await page.click('.account-settings-nav a[href$=personal]');
    await page.click('#profile-keep-editing');
    assert.equal(await page.inputValue('#profile-student'),'1234');
    await page.click('.account-settings-nav a[href$=personal]');
    await page.click('#profile-discard');
    await page.waitForSelector('#account-basics-title');
    await page.goBack();
    await page.waitForSelector('#profile-edit');
    assert.equal(await page.inputValue('#profile-student'),'');
    console.log(channel, username, 'enrollment and recovery downloads passed');
  } finally { await browser.close(); }
}

async function devices() {
  const browser = await chromium.launch({channel:'chrome'});
  let edge;
  try {
    edge = await chromium.launch({channel:'msedge'});
    const login = async (width, client = browser) => {
      const page = await client.newPage({viewport:{width,height:800}});
      page.setDefaultTimeout(6500);
      let securityReads = 0;
      page.on('request', req => { if (req.url() === url+'/api/auth/security') securityReads++; });
      await page.goto(url+'/login');
      await page.fill('[name=username]', 'user');
      await page.click('#login-submit');
      await page.fill('#login-password', password);
      assert.equal(await page.locator('#login-passkey-hint:visible, #login-origin-hint:visible, #login-recover:visible').count(),0);
      await page.click('#login-submit');
      await page.waitForURL(location => location.pathname !== '/login');
      assert(!page.url().includes('#security'));
      await page.goto(url+'/account');
      await page.waitForSelector('#account-basics-title');
      await page.click('.account-settings-nav a[href$=finance]');
      await page.waitForSelector('#profile-edit');
      assert.equal(securityReads,0);
      assert.equal(await page.locator('dialog[open]').count(),0);
      await page.click('.account-settings-nav a[href$=security]');
      await page.waitForSelector('#security-add-totp');
      assert.equal(securityReads,1);
      assert(await page.isVisible('#security-add-passkey'));
      assert.equal(await page.locator('dialog[open]').count(),0);
      return page;
    };
    const here = await login(320), other = await login(1024), selected = await login(1024, edge);
    await here.goto(url+'/account#devices');
    await here.waitForSelector('#device-list li:nth-child(3)');
    assert(await here.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert(await here.locator('#device-list .account-profile-hint').evaluateAll(hints =>
      hints.every(el => el.clientHeight < 1.5 * parseFloat(getComputedStyle(el).lineHeight))));
    const rows = here.locator('#device-list li');
    assert.match(await rows.first().innerText(), /Chrome.*(macOS|Windows|Linux)/);
    assert.equal(await rows.first().locator('button').count(), 0);
    const target = rows.filter({hasText:'Edge'});
    assert.equal(await target.count(), 1);
    assert.match(await target.innerText(), /最近活动\s+\d/);
    await target.locator('button').click();
    await here.click('.account-identity-dialog [data-cancel]');
    assert.equal((await selected.request.get(url+'/api/auth/me')).status(), 200);
    await target.locator('button').click();
    assert.match(await here.innerText('.account-identity-dialog [data-message]'), /Edge/);
    await here.fill('.account-identity-dialog [data-label] input', password);
    await here.click('.account-identity-dialog [data-submit]');
    await here.waitForSelector('#device-list li:nth-child(2):last-child');
    assert.equal(await target.count(), 0);
    assert.equal((await selected.request.get(url+'/api/auth/me')).status(),401);
    await selected.evaluate(() => { void fetch('/api/auth/me'); });
    await selected.waitForURL(url+'/login');
    assert.equal((await other.request.get(url+'/api/auth/me')).status(),200);
    assert.equal((await here.request.get(url+'/api/auth/me')).status(),200);
    await here.click('#device-revoke-others');
    await here.click('.account-identity-dialog [data-cancel]');
    assert.equal(await here.locator('#device-list li').count(),2);
    await here.click('#device-revoke-others');
    await here.fill('.account-identity-dialog [data-label] input', password);
    await here.click('.account-identity-dialog [data-submit]');
    await here.waitForSelector('#device-list li:only-child');
    assert.equal((await other.request.get(url+'/api/auth/me')).status(),401);
    assert.equal((await here.request.get(url+'/api/auth/me')).status(),200);
    console.log('Chrome and Edge: three sessions, labels, cancellation, single and all-other sign-out passed');
  } finally { await edge?.close(); await browser.close(); }
}

(async () => {
  await devices();
  await check('chrome', 'user');
  await check('chrome', 'initial');
  await check('chrome', 'manager');
  await check('msedge', 'finance_manager');
  await check('chrome', 'otp_manager');
})().catch(error => { console.error(error.message.split('\n')[0]); process.exitCode = 1; });
