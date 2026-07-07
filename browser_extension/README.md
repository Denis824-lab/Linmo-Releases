# Lingo Browser Extension

Browser extension for Chrome/Firefox that translates selected text using Lingo.

## Features

- Translate selected text via context menu
- Popup translator with language selection
- Auto-translate selected text when popup opens
- Copy translation to clipboard

## Installation

### Chrome

1. Open `chrome://extensions/`
2. Enable "Developer mode"
3. Click "Load unpacked"
4. Select the `browser_extension` folder

### Firefox

1. Open `about:debugging#/runtime/this-firefox`
2. Click "Load Temporary Add-on"
3. Select `manifest.json` from the `browser_extension` folder

## Usage

1. Select text on any webpage
2. Right-click and choose "Translate with Lingo"
3. Or click the Lingo icon in the toolbar
4. Select source and target languages
5. Click "Translate"

## Configuration

The extension uses Google Translate API (free tier). No API key required.

To use with your Lingo desktop app:
1. Start Lingo desktop app
2. The extension will connect to the local server (if running)
3. Otherwise, it uses Google Translate directly
