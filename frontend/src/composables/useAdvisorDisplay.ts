import { ref } from "vue";

// Keep display choices when changing a symbol or period. A new page always
// starts with optional notifications off and historical pivots hidden.
const effects = ref(true);
const notify = ref(false);
const showHints = ref(true);
const history = ref(false);

export function useAdvisorDisplay() {
  return { effects, notify, showHints, history };
}
