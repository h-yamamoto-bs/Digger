import {
  Button, Popover, PopoverSurface, PopoverTrigger, Radio, RadioGroup, Switch,
} from "@fluentui/react-components";
import { SettingsRegular } from "@fluentui/react-icons";
import { useLayoutEffect, useState } from "react";

import { darkTheme, lightTheme } from "./theme";

export function usePreference(key: string) {
  const [on, set] = useState(() => {
    try { return localStorage.getItem(key) === "1"; } catch { return false; }
  });
  function update(value: boolean) {
    set(value);
    // プライベートブラウズなど、端末に記録できない場合も表示は切り替える。
    try { localStorage.setItem(key, value ? "1" : "0"); } catch { /* 今回のみ */ }
  }
  return [on, update] as const;
}

type Scheme = "system" | "light" | "dark";

function readScheme(): Scheme {
  try {
    const stored = localStorage.getItem("digger.light");
    if (stored === "1") return "light";
    if (stored === "0") return "dark";
  } catch { /* 設定を保存できない場合も OS の配色を使える。 */ }
  return "system";
}

export function useDisplay() {
  const [scheme, setScheme] = useState<Scheme>(readScheme);
  const [osDark, setOsDark] = useState(() => window.matchMedia("(prefers-color-scheme: dark)").matches);
  const light = scheme === "system" ? !osDark : scheme === "light";
  const chooseScheme = (next: Scheme) => {
    setScheme(next);
    try {
      if (next === "system") localStorage.removeItem("digger.light");
      else localStorage.setItem("digger.light", next === "light" ? "1" : "0");
    } catch { /* 今回のみ */ }
  };
  useLayoutEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const changed = () => setOsDark(query.matches);
    changed();
    query.addEventListener("change", changed);
    return () => query.removeEventListener("change", changed);
  }, []);
  const [large, setLarge] = usePreference("digger.large");
  useLayoutEffect(() => {
    const html = document.documentElement;
    html.toggleAttribute("data-light", light);
    html.toggleAttribute("data-large", large);
  }, [light, large]);
  return { scheme, large, chooseScheme, setLarge, theme: light ? lightTheme : darkTheme };
}

export function DisplaySettings({ scheme, large, chooseScheme, setLarge }: ReturnType<typeof useDisplay>) {
  return (
    <Popover positioning={{ position: "below", align: "end" }}>
      <PopoverTrigger disableButtonEnhancement>
        <Button icon={<SettingsRegular />} appearance="subtle" aria-label="表示設定" title="配色と一覧の文字サイズ">
          <span className="dg-display-label">表示</span>
        </Button>
      </PopoverTrigger>
      <PopoverSurface aria-label="表示設定">
        <div className="dg-display-options">
          <strong>配色</strong>
          <RadioGroup aria-label="配色" value={scheme} onChange={(_, data) => chooseScheme(data.value as Scheme)}>
            <Radio value="system" label="システムに合わせる" />
            <Radio value="light" label="明るい配色" />
            <Radio value="dark" label="暗い配色" />
          </RadioGroup>
          <Switch checked={large} onChange={(_, d) => setLarge(d.checked)} label="一覧の文字を大きく" />
        </div>
      </PopoverSurface>
    </Popover>
  );
}
