#!/usr/bin/env node
const fs = require("fs");
const path = require("path");

function positiveFiniteOrDefault(value: any, defaultValue: number) {
  const normalized = Number(value);
  if (!Number.isFinite(normalized) || normalized <= 0) return defaultValue;
  return Math.floor(normalized);
}

function readJsonLines(filePath: string) {
  const raw = fs.readFileSync(filePath, "utf8");
  return raw
    .split(/\r?\n/)
    .map((line: string) => line.trim())
    .filter(Boolean)
    .map((line: string) => JSON.parse(line));
}

function summarizeProfile(records: any[]) {
  const samples = records.filter((record) => record && record.kind === "sample");
  let peakWorkingSetSize = 0;
  let peakPrivateBytes = 0;
  let peakMainUsedHeapSize = 0;
  let peakProcessCount = 0;
  let peakWindowCount = 0;
  const peakByProcessType: Record<string, number> = {};

  for (const sample of samples) {
    const summary = sample.summary || {};
    peakWorkingSetSize = Math.max(peakWorkingSetSize, Number(summary.totalWorkingSetSize || 0));
    peakPrivateBytes = Math.max(peakPrivateBytes, Number(summary.mainPrivateBytes || 0));
    peakMainUsedHeapSize = Math.max(peakMainUsedHeapSize, Number(summary.mainUsedHeapSize || 0));
    peakProcessCount = Math.max(peakProcessCount, Number(summary.totalProcessCount || 0));
    peakWindowCount = Math.max(peakWindowCount, Number(summary.windowCount || 0));

    for (const processMetric of Array.isArray(sample.processes) ? sample.processes : []) {
      const type = String(processMetric?.type || "Unknown");
      const workingSetSize = Number(processMetric?.memory?.workingSetSize || 0);
      peakByProcessType[type] = Math.max(peakByProcessType[type] || 0, workingSetSize);
    }
  }

  return {
    sampleCount: samples.length,
    peakWorkingSetSize,
    peakWorkingSetMb: Math.round(peakWorkingSetSize / 1024),
    peakPrivateBytes,
    peakPrivateMb: Math.round(peakPrivateBytes / 1024),
    peakMainUsedHeapSize,
    peakMainUsedHeapMb: Math.round(peakMainUsedHeapSize / 1024 / 1024),
    peakProcessCount,
    peakWindowCount,
    peakByProcessType,
  };
}

function main() {
  const input = process.argv[2];
  if (!input) {
    console.error("Usage: node dist-app/scripts/memory-budget.js <performance-profile.jsonl> [budgetMb]");
    process.exit(2);
  }

  const budgetMb = positiveFiniteOrDefault(process.argv[3] || process.env["KAIT_DESKTOP_MEMORY_BUDGET_MB"], 1800);
  const records = readJsonLines(input);
  const summary = summarizeProfile(records);
  const status = summary.peakWorkingSetMb > budgetMb ? "fail" : "pass";
  const payload = {
    schemaVersion: 1,
    input: path.resolve(input),
    budgetMb,
    status,
    summary,
  };

  console.log(JSON.stringify(payload, null, 2));
  if (status !== "pass") {
    process.exitCode = 1;
  }
}

main();
