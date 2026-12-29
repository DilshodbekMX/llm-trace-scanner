// Runs before the page is drawn, so that it never flashes in the other colours.
try {
  const theme = JSON.parse(localStorage.getItem("llmscan.theme"));
  if (theme) document.documentElement.dataset.theme = theme;
} catch { /* private window: the colours of the system */ }
