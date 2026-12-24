// The texts of the companion's standing on the start screen and in Profile. Pure and without imports, so node --test
// can check it: every function takes the translator as its last argument.
export function days(n, t) {
  return t("standing.days", { count: n });
}

// "🔥 Streak: 3 days · Mood: <mood> · Relationship: <stage>"; without a mood or a relationship (broken character.yaml), only
// what there is. The mood and stage labels come from the server as they are.
export function standingLine(data, t) {
  const parts = [t("standing.streak", { days: days(data.streak ?? 0, t) })];
  if (data.mood?.label) parts.push(t("standing.mood", { mood: data.mood.label }));
  if (data.stage?.label) parts.push(t("standing.relationship", { stage: data.stage.label }));
  return parts.join(" · ");
}

export function awayLine(data, t) {
  const n = data.days_away ?? 0;
  return n > 0 ? t("standing.away", { days: days(n, t) }) : "";
}

// The affection bar (from 0 to the server's maximum; 100 if it gives none): its value, its maximum, how full it is (%),
// its text and the tone that colours it; null without affection (broken character.yaml).
export function affectionMeter(data, t) {
  if (typeof data.affection !== "number") return null;
  const max = data.affection_max ?? 100;
  const value = Math.min(max, Math.max(0, Math.round(data.affection)));
  return { value, max, percent: Math.round((value / max) * 100), label: t("standing.affection", { value, max }),
    tone: data.mood?.tone ?? "amber" };
}

// The relationship lines in Profile: the conversations and, when the relationship comes from affection, how long it
// lasts.
export function relationLines(data, t) {
  const stage = data.stage;
  if (!stage) return [];
  const lines = [stage.next_at == null
    ? t("standing.conversations_last", { conversations: stage.conversations })
    : t("standing.conversations_next", { conversations: stage.conversations, next: stage.next_at })];
  if (stage.by_affection) {
    const label = stage.label.charAt(0).toUpperCase() + stage.label.slice(1);
    lines.push(t("standing.by_affection", { stage: label, from: stage.affection_from, base: stage.base_label }));
  }
  return lines;
}
