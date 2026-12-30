const { buildPayload } = require("./payload");

function route() {
  return buildPayload();
}

module.exports = { route };
