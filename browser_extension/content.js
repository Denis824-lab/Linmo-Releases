chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.action === 'showTranslation') {
    showTranslationPopup(message.original, message.translated);
  }
});

function showTranslationPopup(original, translated) {
  const existing = document.getElementById('lingo-popup');
  if (existing) existing.remove();

  const popup = document.createElement('div');
  popup.id = 'lingo-popup';
  popup.innerHTML = `
    <style>
      #lingo-popup {
        position: fixed;
        top: 20px;
        right: 20px;
        width: 300px;
        background: #1a1a2e;
        color: #ffffff;
        border-radius: 12px;
        box-shadow: 0 4px 20px rgba(0,0,0,0.3);
        z-index: 999999;
        font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
        overflow: hidden;
      }
      #lingo-popup .header {
        background: #2f6dd5;
        padding: 10px 14px;
        display: flex;
        justify-content: space-between;
        align-items: center;
      }
      #lingo-popup .header h3 {
        margin: 0;
        font-size: 14px;
        font-weight: 600;
      }
      #lingo-popup .close-btn {
        background: none;
        border: none;
        color: white;
        font-size: 18px;
        cursor: pointer;
        padding: 0;
        line-height: 1;
      }
      #lingo-popup .content {
        padding: 14px;
      }
      #lingo-popup .original {
        font-size: 12px;
        color: #999;
        margin-bottom: 8px;
        word-break: break-word;
      }
      #lingo-popup .translated {
        font-size: 14px;
        color: #fff;
        word-break: break-word;
      }
      #lingo-popup .copy-btn {
        width: 100%;
        margin-top: 10px;
        padding: 8px;
        background: #2ecc71;
        color: white;
        border: none;
        border-radius: 6px;
        font-size: 12px;
        cursor: pointer;
      }
      #lingo-popup .copy-btn:hover {
        background: #27ae60;
      }
    </style>
    <div class="header">
      <h3>Lingo</h3>
      <button class="close-btn">&times;</button>
    </div>
    <div class="content">
      <div class="original">${escapeHtml(original)}</div>
      <div class="translated">${escapeHtml(translated)}</div>
      <button class="copy-btn">Copy translation</button>
    </div>
  `;

  document.body.appendChild(popup);

  popup.querySelector('.close-btn').addEventListener('click', () => {
    popup.remove();
  });

  popup.querySelector('.copy-btn').addEventListener('click', () => {
    navigator.clipboard.writeText(translated).then(() => {
      const btn = popup.querySelector('.copy-btn');
      btn.textContent = 'Copied!';
      setTimeout(() => {
        btn.textContent = 'Copy translation';
      }, 2000);
    });
  });

  setTimeout(() => {
    if (popup.parentNode) {
      popup.remove();
    }
  }, 10000);
}

function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}
