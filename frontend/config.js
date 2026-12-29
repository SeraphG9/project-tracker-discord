// Deployment configuration for the frontend. This is the only
// frontend file that differs between deployments; edit these
// values for your server (see README "セルフホスト手順").
window.PROJECT_TRACKER_CONFIG = {
  // API base URL (outside Discord; inside Discord the /pt URL
  // mapping is used instead).
  apiBase: 'https://example.com/api/project-tracker',
  // Public frontend URL, used for shareable ticket links.
  frontendUrl: 'https://example.github.io/project-tracker/',
  // Edit-session page URL (served from the API host).
  editPageUrl: 'https://example.com/project-tracker-edit.html',
  // Discord application (client) ID, fallback if the API does
  // not report one.
  discordClientId: '',
  // Guild IDs of servers that show no Assignment Pending page.
  noWaitingCircles: []
};
