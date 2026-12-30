"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld(
  "kaitCore",
  Object.freeze({
    environment: Object.freeze({
      host: "electron",
      platform: process.platform,
    }),
    windowControls: Object.freeze({
      minimize: () => ipcRenderer.send("kait-core:minimize"),
      maximize: () => ipcRenderer.send("kait-core:maximize"),
      close: () => ipcRenderer.send("kait-core:close"),
    }),
  }),
);
