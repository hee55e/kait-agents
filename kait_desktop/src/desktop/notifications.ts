function createDesktopNotifier({ Notification, logger = console }: { Notification: any; logger?: any }) {
  return function notifyDesktop(title: any, body: any) {
    try {
      if (Notification && Notification.isSupported()) {
        new Notification({ title, body, silent: true }).show();
        return;
      }
    } catch {}

    logger.log(`[KAIT Desktop] ${title}: ${body}`);
  };
}

module.exports = {
  createDesktopNotifier,
};
