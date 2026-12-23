// Runs before the first paint, so the page never flashes in the wrong theme.
try {
  const theme = localStorage.getItem("waypost.theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // no storage allowed: follow the system
}
