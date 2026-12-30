/**
 * Telemetry Service
 * 
 * High-frequency metrics aggregator.
 * Decouples metric collection from React state updates to prevent render trashing.
 * 
 * Strategy:
 * - Collectors increment raw counters (0 overhead)
 * - Monitor polls these counters every 1s (1 render/sec)
 */

interface MetricState {
  // Counters (Reset every second)
  sse: number
  ws: number
  render: number
  
  // Gauges (Persistent current value)
  nodes: number
  edges: number
  animations: number
}

class TelemetryService {
  private state: MetricState = {
    sse: 0,
    ws: 0,
    render: 0,
    nodes: 0,
    edges: 0,
    animations: 0
  }

  // --- Writers (Called frequently) ---

  trackEvent(type: 'sse' | 'ws' | 'render') {
    this.state[type]++
  }

  setGauge(type: 'nodes' | 'edges' | 'animations', value: number) {
    this.state[type] = value
  }

  // --- Readers (Called by Monitor) ---

  /**
   * Returns current accumulated stats and resets counters
   * This should be called exactly once per second by the monitor
   */
  snapshot() {
    const snapshot = { ...this.state }
    
    // Reset throughput counters
    this.state.sse = 0
    this.state.ws = 0
    this.state.render = 0
    
    return snapshot
  }

  /**
   * Get current values without resetting (for debugging)
   */
  peek() {
    return { ...this.state }
  }
}

export const telemetry = new TelemetryService()
