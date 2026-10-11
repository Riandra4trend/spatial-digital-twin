// Colours shared by the 2D plan and the 3D scene that are not theme tokens (kept free of three.js, so plan-only
// pages do not load it).

/** Colour of objects without a material or library colour (2D and 3D). */
export const OBJECT_FALLBACK = "#C9B8AC";

/** Categorical zone colours (zones may override them with their own colour). */
export const ZONE_COLORS: Record<string, string> = {
  seating: "#7cb342", queue: "#fb8c00", service: "#8e24aa", kitchen: "#8d6e63", stage: "#5e35b1", dance_floor: "#3949ab",
  entrance: "#42a5f5", checkout: "#ef6c00", storage: "#78909c", picking: "#ffb300", packing: "#5e35b1", office: "#9ccc65",
  meeting: "#5c6bc0", circulation: "#26a69a", standing: "#ec407a", no_go: "#e53935", display: "#26a69a", waiting: "#ffa726", other: "#90a4ae",
};
