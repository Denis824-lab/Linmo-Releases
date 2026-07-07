chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'translate-selection',
    title: 'Translate with Lingo',
    contexts: ['selection']
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === 'translate-selection' && info.selectionText) {
    const text = info.selectionText;

    chrome.storage.local.get(['sourceLang', 'targetLang'], (result) => {
      const source = result.sourceLang || 'auto';
      const target = result.targetLang || 'ru';

      const url = new URL('https://translate.googleapis.com/translate_a/single');
      url.searchParams.set('client', 'gtx');
      url.searchParams.set('sl', source);
      url.searchParams.set('tl', target);
      url.searchParams.set('dt', 't');
      url.searchParams.set('q', text);

      fetch(url.toString())
        .then(resp => resp.json())
        .then(data => {
          if (data && data[0]) {
            const translated = data[0].map(item => item[0]).join('');
            chrome.tabs.sendMessage(tab.id, {
              action: 'showTranslation',
              original: text,
              translated: translated
            });
          }
        })
        .catch(err => console.error('Translation failed:', err));
    });
  }
});
