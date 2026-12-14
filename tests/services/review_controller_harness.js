async function reviewControllerContracts() {
    'use strict';

    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const path = require('node:path');
    const vm = require('node:vm');

    function element() {
        const handlers = new Map();
        return {
            checked: false,
            children: [],
            dataset: {},
            textContent: '',
            value: '',
            addEventListener(type, handler) { handlers.set(type, handler); },
            fire(type) { return handlers.get(type)?.({ target: this }); },
            click() { return this.fire('click'); },
            replaceChildren(...children) {
                this.children = children;
                this.replaceCount = (this.replaceCount || 0) + 1;
            },
        };
    }

    class Storage {
        constructor() { this.value = null; this.failWrite = false; this.writes = 0; }
        getItem() { return this.value; }
        setItem(_key, value) {
            this.writes++;
            if (this.failWrite) throw new Error('quota');
            this.value = value;
        }
    }

    class FakeBlob {
        constructor(parts, options) { this.parts = parts; this.type = options.type; }
    }

    const timers = [];
    const downloads = [];
    const revoked = [];
    const objectUrls = new Map();
    let nextUrl = 0;
    const documentObject = {
        createElement(tag) {
            assert.equal(tag, 'a');
            const link = element();
            link.click = () => downloads.push({ href: link.href, download: link.download });
            return link;
        },
    };
    const confirmations = [];
    let confirmed = false;
    const context = {
        Blob: FakeBlob,
        Date,
        Map,
        Option: class Option {
            constructor(text, value) { this.text = text; this.value = value; }
        },
        Set,
        TextDecoder,
        URL: {
            createObjectURL(blob) {
                const url = `blob:review-${++nextUrl}`;
                objectUrls.set(url, blob);
                return url;
            },
            revokeObjectURL(url) { revoked.push(url); },
        },
        document: documentObject,
        window: {
            navigator: { locks: { request: (_key, action) => action() } },
            setTimeout(callback) { timers.push(callback); },
            confirm(message) {
                confirmations.push(message);
                return confirmed;
            },
        },
    };
    context.globalThis = context;

    const assets = path.join(__dirname, '..', '..', 'src', 'frame_compare', 'services', 'report', 'assets');
    const formatAsset = path.join(assets, 'viewer_format.js');
    const asset = path.join(assets, 'review_state.js');
    vm.runInNewContext(`${fs.readFileSync(formatAsset, 'utf8')}\n${fs.readFileSync(asset, 'utf8')}\nglobalThis.__ReviewState = ReviewState;`, context, { filename: asset });
    const ReviewState = context.__ReviewState;
    const reportId = `report_${'c'.repeat(32)}`;

    function clipDisplay(label) {
        return {
            label,
            display: {
                primary: label,
                release: '',
                control: label,
                micro: label,
                filename: `${label}.mkv`,
            },
        };
    }

    function exported(reviews) {
        return JSON.stringify({
            format: 'frame-compare-review',
            schema_version: 1,
            report: { id: reportId, payload_version: '1.4' },
            reviews,
            exported_at: '2026-07-14T16:30:00.000Z',
        });
    }

    function record(ordinal, note = '') {
        return {
            frame_ordinal: ordinal,
            bookmark: true,
            tag: null,
            note,
            preferred_clip_id: null,
        };
    }

    function file(name, contents) {
        return Object.assign(new Blob([contents]), { name });
    }

    const dom = {
        reviewFrame: element(),
        reviewBookmark: element(),
        reviewTag: element(),
        reviewNote: element(),
        reviewNoteCount: element(),
        reviewPreferred: element(),
        reviewStatus: element(),
        reviewExport: element(),
        reviewImportTrigger: element(),
        reviewImport: element(),
    };
    dom.reviewImport.click = () => { dom.reviewImport.opened = true; };

    let storage = new Storage();
    const announcements = [];
    const viewer = {
        dom,
        state: {
            currentFrameIdx: 0,
            data: {
                report_id: reportId,
                version: '1.4',
                frames: [{}, {}, {}],
                clips: [clipDisplay('Reference'), clipDisplay('Encode')],
            },
        },
        clipDisplay(clip) { return clip.display.control; },
        localStorage: () => storage,
        announce(message) { announcements.push(message); },
        setText(target, text) { target.textContent = String(text); },
    };

    const controller = ReviewState.createController(viewer);
    controller.bind();
    controller.render();

    const { model } = controller;
    const status = () => dom.reviewStatus.textContent;
    function selectFile(selected) {
        dom.reviewImport.value = selected.name;
        dom.reviewImport.files = [selected];
        return dom.reviewImport.fire('change');
    }

    async function chooseFile(selected) {
        assert.equal(dom.reviewImport.value, '');
        await selectFile(selected);
        assert.equal(dom.reviewImport.value, '');
    }

    function deferredFile(name) {
        let resolve;
        let reject;
        const pending = new Promise((resolveRead, rejectRead) => {
            resolve = resolveRead;
            reject = rejectRead;
        });
        return { file: { name, size: 100, arrayBuffer: () => pending }, resolve, reject };
    }

    assert.equal(dom.reviewPreferred.replaceCount, 1);
    assert.equal(announcements.length, 0);
    assert.equal(status(), '0 review records saved in this browser.');
    dom.reviewImportTrigger.click();
    assert.equal(dom.reviewImport.opened, true);
    const initial = record(1, 'initial 😀');

    // Another tab can save notes after this tab loads an empty review.
    const otherTab = ReviewState.create({
        reportId, payloadVersion: '1.4', frameCount: 3, clipCount: 2, storage,
    });
    assert.equal(otherTab.mutate(2, { note: 'saved in another tab' }), true);
    const otherTabBytes = storage.value;
    await chooseFile(file('initial.json', exported([initial])));
    assert.equal(confirmations.pop(), 'Replace 1 saved review record with 1 imported record?');
    assert.equal(status(), 'Import cancelled. No changes were made.');
    assert.equal(storage.value, otherTabBytes);
    assert.equal(model.all().length, 0);
    assert.equal(otherTab.mutate(2, { note: '' }), true);

    await chooseFile(file('initial.json', exported([initial])));
    assert.deepEqual(confirmations, []);
    assert.equal(status(), 'Review import applied.');
    assert.deepEqual(JSON.parse(storage.value).reviews, [initial]);

    viewer.state.currentFrameIdx = 1;
    controller.render();
    assert.equal(dom.reviewFrame.textContent, 'Frame 2 of 3');
    assert.equal(dom.reviewBookmark.checked, true);
    assert.equal(dom.reviewTag.value, '');
    assert.equal(dom.reviewNote.value, initial.note);
    assert.equal(dom.reviewNoteCount.textContent, '9 / 1000');
    assert.equal(dom.reviewPreferred.value, '');
    assert.equal(status(), '1 review record saved in this browser.');

    const savedRecord = () => JSON.parse(storage.value).reviews[0];
    dom.reviewBookmark.checked = false;
    await dom.reviewBookmark.fire('change');
    assert.equal(savedRecord().bookmark, false);
    dom.reviewTag.value = 'detail';
    await dom.reviewTag.fire('change');
    assert.equal(savedRecord().tag, 'detail');
    dom.reviewPreferred.value = 'clip:1';
    await dom.reviewPreferred.fire('change');
    assert.equal(savedRecord().preferred_clip_id, 'clip:1');
    const note = '😀'.repeat(1000);
    dom.reviewNote.value = note + 'x';
    await dom.reviewNote.fire('input');
    assert.equal(dom.reviewNote.value, note);
    assert.equal(savedRecord().note, note);
    assert.equal(dom.reviewNoteCount.textContent, '1000 / 1000');

    const literalNote = '<img src=x onerror=alert(1)>';
    dom.reviewNote.value = literalNote;
    await dom.reviewNote.fire('input');
    assert.equal(savedRecord().note, literalNote);
    viewer.announce('Lens on.');
    controller.render();
    assert.equal(dom.reviewNote.value, literalNote);
    assert.equal(dom.reviewPreferred.replaceCount, 1);
    assert.equal(announcements.at(-1), 'Lens on.');

    await dom.reviewExport.click();
    const download = downloads.at(-1);
    assert.equal(download.download, `${reportId}-review.json`);
    const downloadedBlob = objectUrls.get(download.href);
    assert.equal(downloadedBlob.type, 'application/json;charset=utf-8');
    assert.equal(downloadedBlob.parts.length, 1);
    assert.equal(downloadedBlob.parts[0].endsWith('\n'), true);
    const downloaded = JSON.parse(downloadedBlob.parts[0]);
    assert.equal(downloaded.report.id, reportId);
    assert.deepEqual(downloaded.reviews, [savedRecord()]);
    assert.equal(revoked.includes(download.href), false);
    timers.splice(0).forEach(callback => callback());
    assert.equal(revoked.includes(download.href), true);
    assert.equal(status(), 'Review JSON exported.');

    const incoming = [record(0, 'first note'), record(2, 'second note')];
    const replacement = file('replacement.json', exported(incoming));
    const originalBytes = storage.value;
    await chooseFile(replacement);
    const question = 'Replace 1 saved review record with 2 imported records?';
    assert.deepEqual(confirmations, [question]);
    assert.equal(status(), 'Import cancelled. No changes were made.');
    assert.equal(model.get(1).note, literalNote);
    assert.equal(storage.value, originalBytes);

    confirmed = true;
    await chooseFile(replacement);
    assert.deepEqual(confirmations, [question, question]);
    assert.equal(status(), 'Review import applied.');
    assert.equal(model.get(1).note, '');
    assert.equal(dom.reviewNote.value, '');
    assert.deepEqual(JSON.parse(storage.value).reviews, incoming);

    const replacedBytes = storage.value;
    const priorWrites = storage.writes;
    // Lossy decoding would turn this byte inside a note into a valid replacement character.
    const malformed = Buffer.from(exported([record(1, '!')]));
    malformed[malformed.indexOf('!')] = 0xff;
    await chooseFile(file('invalid-utf8.json', malformed));
    assert.equal(status(), 'Import must be strict UTF-8. No changes were made.');
    assert.equal(confirmations.length, 2);
    assert.equal(storage.writes, priorWrites);
    assert.equal(storage.value, replacedBytes);
    assert.deepEqual(JSON.parse(JSON.stringify(model.all())), incoming);

    await chooseFile(file('invalid.json', '{bad'));
    assert.equal(status(), 'Import is not valid JSON. No changes were made.');
    await chooseFile({
        name: 'review.txt',
        async arrayBuffer() { assert.fail('a refused extension must not be read'); },
    });
    assert.equal(status(), 'Choose one .json review file. No changes were made.');
    await chooseFile({
        name: 'unreadable.json',
        async arrayBuffer() { throw new Error('File could not be read.'); },
    });
    assert.equal(status(), 'File could not be read. No changes were made.');
    let oversizedRead = false;
    await chooseFile({
        name: 'oversized.json',
        size: 8 * 1024 * 1024 + 1,
        async arrayBuffer() {
            oversizedRead = true;
            return new ArrayBuffer(0);
        },
    });
    assert.equal(oversizedRead, false);
    assert.match(status(), /^Import exceeds .* bytes\. No changes were made\.$/);
    assert.equal(confirmations.length, 2);
    assert.equal(storage.value, replacedBytes);
    assert.deepEqual(JSON.parse(JSON.stringify(model.all())), incoming);
    assert.equal(dom.reviewStatus.dataset.tone, 'warning');

    const refusedStatus = 'Choose one .json review file. No changes were made.';
    const stale = deferredFile('slow.json');
    const staleImport = selectFile(stale.file);
    await selectFile(file('newer.txt', exported(incoming)));
    assert.equal(dom.reviewImport.value, '');
    assert.equal(status(), refusedStatus);
    stale.resolve(await file('slow.json', exported([initial])).arrayBuffer());
    await staleImport;
    assert.equal(confirmations.length, 2);
    assert.equal(storage.value, replacedBytes);
    assert.deepEqual(JSON.parse(JSON.stringify(model.all())), incoming);
    assert.equal(status(), refusedStatus);

    const staleFailure = deferredFile('slow-error.json');
    const staleFailedImport = selectFile(staleFailure.file);
    const latest = deferredFile('latest.json');
    const latestImport = selectFile(latest.file);
    staleFailure.reject(new Error('Superseded read failed.'));
    await staleFailedImport;
    assert.equal(confirmations.length, 2);
    assert.equal(status(), refusedStatus);
    assert.equal(dom.reviewImport.value, latest.file.name);
    latest.resolve(await replacement.arrayBuffer());
    await latestImport;
    assert.equal(confirmations.length, 3);
    assert.equal(status(), 'Review import applied.');
    assert.equal(dom.reviewImport.value, '');
    assert.equal(storage.value, replacedBytes);

    const warning = ReviewState.constants.PERSISTENCE_WARNING;
    storage.failWrite = true;
    await chooseFile(file('memory.json', exported([initial])));
    assert.equal(confirmations.at(-1), 'Replace 2 saved review records with 1 imported record?');
    assert.equal(status(), `Review import applied. ${warning}`);
    assert.equal(dom.reviewStatus.dataset.tone, 'warning');
    assert.equal(model.get(1).note, initial.note);
    assert.equal(dom.reviewNote.value, initial.note);
    assert.equal(storage.value, replacedBytes);
    dom.reviewBookmark.checked = false;
    await dom.reviewBookmark.fire('change');
    assert.equal(model.get(1).bookmark, false);
    assert.equal(status(), warning);
    assert.equal(announcements.at(-1), warning);
    await dom.reviewExport.click();
    assert.equal(status(), `Review JSON exported. ${warning}`);

    for (const [unavailableStorage, expected] of [
        [null, warning],
        [Object.assign(new Storage(), { value: '{bad' }),
            'Stored review data is corrupt or unsupported; it was ignored and left untouched.'],
    ]) {
        storage = unavailableStorage;
        const starting = ReviewState.createController(viewer);
        const before = announcements.length;
        starting.render();
        starting.render({ force: true });
        assert.deepEqual(announcements.slice(before), [expected]);
        assert.equal(status(), expected);
    }

    // Rereading corrupt storage during import must preserve the export advice after a failed save.
    storage = Object.assign(new Storage(), { value: '{bad', failWrite: true });
    const corruptTarget = ReviewState.createController(viewer);
    corruptTarget.bind();
    corruptTarget.render();
    dom.reviewBookmark.checked = true;
    await dom.reviewBookmark.fire('change');
    assert.equal(corruptTarget.model.status().memoryOnly, true);
    assert.equal(status(), warning);
    confirmed = true;
    await chooseFile(file('recover.json', exported([initial])));
    assert.equal(confirmations.at(-1), 'Replace 1 saved review record with 1 imported record?');
    assert.match(status(), /^Review import applied\./);
    assert.ok(status().includes(warning), status());
    assert.equal(dom.reviewStatus.dataset.tone, 'warning');
    assert.equal(corruptTarget.model.get(1).note, initial.note);
    assert.equal(storage.value, '{bad');

    // A large report must still accept its own escape-heavy export.
    const frameCount = 1400;
    viewer.state.data.frames = Array.from({ length: frameCount }, () => ({}));
    storage = new Storage();
    const largeTarget = ReviewState.createController(viewer);
    largeTarget.bind();
    const largeSource = ReviewState.create({ reportId, payloadVersion: '1.4', frameCount, clipCount: 2 });
    const escapedNote = '\u0000'.repeat(1000);
    largeSource.replaceAll(Array.from({ length: frameCount }, (_, ordinal) => record(ordinal, escapedNote)));
    const largeFile = file('large.json', largeSource.exportText());
    assert.ok(largeFile.size > 8 * 1024 * 1024);
    await chooseFile(largeFile);
    assert.equal(status(), 'Review import applied.');
    assert.equal(largeTarget.model.status().count, frameCount);
    assert.equal(largeTarget.model.get(frameCount - 1).note, escapedNote);

    // Once quota fails, new input and export must still follow already queued edits.
    storage = Object.assign(new Storage(), { failWrite: true });
    const quota = ReviewState.createController(viewer);
    quota.bind();
    quota.render();
    dom.reviewNote.value = 'first';
    const firstSave = dom.reviewNote.fire('input');
    dom.reviewNote.value = 'second';
    const secondSave = dom.reviewNote.fire('input');
    await firstSave;
    assert.equal(quota.model.status().memoryOnly, true);
    dom.reviewNote.value = 'latest';
    const lastSave = dom.reviewNote.fire('input');
    await dom.reviewExport.click();
    const downloadAfterQuota = objectUrls.get(downloads.at(-1).href);
    assert.equal(JSON.parse(downloadAfterQuota.parts[0]).reviews[0].note, 'latest');
    await Promise.all([secondSave, lastSave]);
    assert.equal(quota.model.get(viewer.state.currentFrameIdx).note, 'latest');
    assert.equal(storage.writes, 1);

    // A refused lock cannot safely fall back to writing without coordination.
    storage = new Storage();
    context.window.navigator.locks.request = () => Promise.reject(new Error('denied'));
    const denied = ReviewState.createController(viewer);
    denied.bind();
    denied.render();
    dom.reviewBookmark.checked = true;
    await dom.reviewBookmark.fire('change');
    assert.equal(status(), warning);
    assert.equal(storage.writes, 0);
    assert.equal(JSON.parse(denied.model.exportText()).reviews[0].bookmark, true);
}

module.exports = { reviewControllerContracts };
if (require.main === module) require('./harness_runner').run(module.exports);
