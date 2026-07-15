const inputText = document.getElementById('input-text');
const resultDiv = document.getElementById('result');
const translateBtn = document.getElementById('translate-btn');
const statusDiv = document.getElementById('status');
const sourceLang = document.getElementById('source-lang');
const targetLang = document.getElementById('target-lang');

let isTranslating = false;

async function translateOnDevice(text, source, target) {
  // Translator is feature-detected in the extension document, not the MV3
  // service worker. Chromium exposes this experimental API only in supported
  // document contexts; desktop Lingo never depends on Chrome being present.
  if (!globalThis.Translator || typeof globalThis.Translator.availability !== 'function') return null;
  const availability = await globalThis.Translator.availability({ sourceLanguage: source, targetLanguage: target });
  if (availability === 'unavailable') return null;
  const translator = await globalThis.Translator.create({ sourceLanguage: source, targetLanguage: target });
  try {
    return await translator.translate(text);
  } finally {
    translator.destroy?.();
  }
}

translateBtn.addEventListener('click', async () => {
  const text = inputText.value.trim();
  if (!text || isTranslating) return;

  isTranslating = true;
  translateBtn.disabled = true;
  statusDiv.textContent = 'Translating...';
  statusDiv.className = 'status';
  resultDiv.textContent = '';
  resultDiv.className = 'result-area empty';

  try {
    const source = sourceLang.value;
    const target = targetLang.value;
    let translated = source === 'auto' ? null : await translateOnDevice(text, source, target);
    if (translated) {
      resultDiv.textContent = translated;
      resultDiv.className = 'result-area';
      statusDiv.textContent = 'Translated on this device';
      statusDiv.className = 'status success';
    } else {
      const url = new URL('https://translate.googleapis.com/translate_a/single');
      url.searchParams.set('client', 'gtx');
      url.searchParams.set('sl', source);
      url.searchParams.set('tl', target);
      url.searchParams.set('dt', 't');
      url.searchParams.set('q', text);
      const resp = await fetch(url.toString());
      const data = await resp.json();
      if (!data || !data[0]) throw new Error('Invalid response');
      resultDiv.textContent = data[0].map(item => item[0]).join('');
      resultDiv.className = 'result-area';
      statusDiv.textContent = 'Translation complete';
      statusDiv.className = 'status success';
    }
  } catch (error) {
    statusDiv.textContent = 'Translation failed: ' + error.message;
    statusDiv.className = 'status error';
    resultDiv.textContent = 'Error: ' + error.message;
    resultDiv.className = 'result-area';
  } finally {
    isTranslating = false;
    translateBtn.disabled = false;
  }
});

inputText.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    translateBtn.click();
  }
});

chrome.storage.local.get(['sourceLang', 'targetLang'], (result) => {
  if (result.sourceLang) sourceLang.value = result.sourceLang;
  if (result.targetLang) targetLang.value = result.targetLang;
});

sourceLang.addEventListener('change', () => {
  chrome.storage.local.set({ sourceLang: sourceLang.value });
});

targetLang.addEventListener('change', () => {
  chrome.storage.local.set({ targetLang: targetLang.value });
});

chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  if (tabs[0]) {
    chrome.scripting.executeScript({
      target: { tabId: tabs[0].id },
      func: () => {
        const selection = window.getSelection();
        return selection ? selection.toString() : '';
      }
    }, (results) => {
      if (results && results[0] && results[0].result) {
        inputText.value = results[0].result;
        if (inputText.value.trim()) {
          translateBtn.click();
        }
      }
    });
  }
});
