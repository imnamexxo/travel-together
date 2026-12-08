import type { DayWeather } from '@/api/client';

const ICONS: Record<DayWeather['condition'], string> = {
  clear: '☀️', clouds: '☁️', rain: '🌧️', drizzle: '🌦️', thunder: '⛈️', snow: '❄️', mist: '🌫️',
};

export function weatherIcon(w: DayWeather): string {
  return ICONS[w.condition];
}

/** 날짜 탭에 넣는 짧은 표시. 예: "☀️ 15°/7°" */
export function weatherShort(w: DayWeather): string {
  return `${weatherIcon(w)} ${Math.round(w.temp_max)}°/${Math.round(w.temp_min)}°`;
}

/** 고른 날짜 아래 한 줄. 강수 확률은 20% 이상일 때만. 예: "🌧️ 가벼운 비 · 7°~15° · 비 올 확률 60%" */
export function weatherLine(w: DayWeather): string {
  const parts = [`${weatherIcon(w)} ${w.description}`, `${Math.round(w.temp_min)}°~${Math.round(w.temp_max)}°`];
  if (w.precipitation_chance >= 0.2) parts.push(`${w.condition === 'snow' ? '눈' : '비'} 올 확률 ${Math.round(w.precipitation_chance * 100)}%`);
  return parts.join(' · ');
}
