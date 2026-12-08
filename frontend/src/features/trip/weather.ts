import type { DayWeather } from '@/api/client';

const ICONS: Record<DayWeather['condition'], string> = {
  clear: '☀️', clouds: '☁️', rain: '🌧️', drizzle: '🌦️', thunder: '⛈️', snow: '❄️', mist: '🌫️',
};

export function weatherIcon(w: DayWeather): string {
  return ICONS[w.condition];
}

/** 최고·최저가 같으면 하나만. */
function temps(w: DayWeather, separator: string, highFirst: boolean): string {
  const high = Math.round(w.temp_max);
  const low = Math.round(w.temp_min);
  if (high === low) return `${high}°`;
  return highFirst ? `${high}°${separator}${low}°` : `${low}°${separator}${high}°`;
}

/** 날짜 탭에 넣는 짧은 표시. 예: "☀️ 15°/7°", 최고·최저가 같으면 "☁️ 12°" */
export function weatherShort(w: DayWeather): string {
  return `${weatherIcon(w)} ${temps(w, '/', true)}`;
}

/**
 * 고른 날짜 아래 한 줄. 강수 확률은 20% 이상일 때만.
 * 예: "🌧️ 약한 비 · 7°~15° · 비 올 확률 60%"
 * 오늘처럼 일부 시간대만 예보가 있으면 기온이 하루 전체 값이 아니라고 알린다.
 */
export function weatherLine(w: DayWeather): string {
  const parts = [`${weatherIcon(w)} ${w.description}`, temps(w, '~', false)];
  if (w.precipitation_chance >= 0.2) parts.push(`${w.condition === 'snow' ? '눈' : '비'} 올 확률 ${Math.round(w.precipitation_chance * 100)}%`);
  if (w.partial) parts.push('일부 시간대 예보');
  return parts.join(' · ');
}
