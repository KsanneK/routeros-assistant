import { useState } from 'react';
import type { ExtensionSettings, ThemePreference } from '../../shared/messages';

interface SettingsModalProps {
  initial: ExtensionSettings;
  onClose: () => void;
  onSave: (settings: ExtensionSettings) => Promise<void>;
}

export function SettingsModal({ initial, onClose, onSave }: SettingsModalProps) {
  const [form, setForm] = useState<ExtensionSettings>(initial);
  const [saving, setSaving] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await onSave(form);
      onClose();
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop">
      <form className="modal" onSubmit={(e) => void handleSubmit(e)}>
        <h3>Connection &amp; Appearance Settings</h3>

        <div className="field">
          <label htmlFor="theme">Theme</label>
          <select
            id="theme"
            value={form.theme}
            onChange={(e) => setForm({ ...form, theme: e.target.value as ThemePreference })}
          >
            <option value="system">System (follow browser)</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </div>

        <div className="field">
          <label htmlFor="backendUrl">FastAPI Backend URL</label>
          <input
            id="backendUrl"
            value={form.backendUrl}
            onChange={(e) => setForm({ ...form, backendUrl: e.target.value })}
            placeholder="http://localhost:8000"
            required
          />
        </div>

        <p>Router target and credentials are configured on the local backend.
          Enter the separate action key only when reviewing a change. Never paste secrets into chat.</p>

        <div className="proposal-actions" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={saving}>
            {saving ? 'Saving...' : 'Save'}
          </button>
        </div>
      </form>
    </div>
  );
}
