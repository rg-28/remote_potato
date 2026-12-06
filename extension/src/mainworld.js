// Remote Potato: runs in the page's own JavaScript world (content scripts can't see page objects).
// Records the page's Media Session handlers ("nexttrack", "previoustrack", ...) - the same ones the
// keyboard's media keys trigger - so content.js can invoke them by dispatching a
// "remote-potato:action" event. The event is cancelled when the page had a handler for it.
'use strict';

(() => {
  const session = navigator.mediaSession;
  if (!session || session.__remotePotato) return;
  const handlers = new Map();
  const setActionHandler = session.setActionHandler.bind(session);

  session.setActionHandler = function (action, handler) {
    if (typeof handler === 'function') handlers.set(action, handler);
    else handlers.delete(action);
    return setActionHandler(action, handler);
  };
  Object.defineProperty(session, '__remotePotato', { value: true });

  document.addEventListener('remote-potato:action', (event) => {
    const handler = handlers.get(event.detail);
    if (!handler) return;
    event.preventDefault();
    try {
      handler({ action: event.detail });
    } catch (err) {
      console.warn('Remote Potato: media session handler failed', err);
    }
  });
})();
