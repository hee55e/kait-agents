type MCPServerPresetKind = 'production' | 'reference'

export interface MCPServerPreset {
  id: string
  kind: MCPServerPresetKind
  nameKey: string
  descriptionKey: string
  configJson: string
}

function toPresetJson(serverName: string, config: Record<string, unknown>): string {
  return JSON.stringify(
    {
      mcpServers: {
        [serverName]: config,
      },
    },
    null,
    2
  )
}

export const MCP_SERVER_PRESETS: MCPServerPreset[] = [
  {
    id: 'mapbox',
    kind: 'production',
    nameKey: 'mcpPanel.presets.items.mapbox.name',
    descriptionKey: 'mcpPanel.presets.items.mapbox.description',
    configJson: toPresetJson('mapbox', {
      transport: 'stdio',
      command: 'npx',
      args: [
        '-y',
        '--silent',
        '--registry=https://registry.npmjs.org/',
        '@mapbox/mcp-server',
        '--stdio',
      ],
      env: {
        MAPBOX_ACCESS_TOKEN: '<YOUR_MAPBOX_ACCESS_TOKEN>',
      },
    }),
  },
  {
    id: 'map',
    kind: 'reference',
    nameKey: 'mcpPanel.presets.items.map.name',
    descriptionKey: 'mcpPanel.presets.items.map.description',
    configJson: toPresetJson('map', {
      transport: 'stdio',
      command: 'npx',
      args: [
        '-y',
        '--silent',
        '--registry=https://registry.npmjs.org/',
        '@modelcontextprotocol/server-map',
        '--stdio',
      ],
    }),
  },
  {
    id: 'wikiExplorer',
    kind: 'reference',
    nameKey: 'mcpPanel.presets.items.wikiExplorer.name',
    descriptionKey: 'mcpPanel.presets.items.wikiExplorer.description',
    configJson: toPresetJson('wiki-explorer', {
      transport: 'stdio',
      command: 'npx',
      args: [
        '-y',
        '--silent',
        '--registry=https://registry.npmjs.org/',
        '@modelcontextprotocol/server-wiki-explorer',
        '--stdio',
      ],
    }),
  },
  {
    id: 'pdf',
    kind: 'reference',
    nameKey: 'mcpPanel.presets.items.pdf.name',
    descriptionKey: 'mcpPanel.presets.items.pdf.description',
    configJson: toPresetJson('pdf', {
      transport: 'stdio',
      command: 'npx',
      args: [
        '-y',
        '--silent',
        '--registry=https://registry.npmjs.org/',
        '@modelcontextprotocol/server-pdf',
        '--stdio',
      ],
    }),
  },
  {
    id: 'systemMonitor',
    kind: 'reference',
    nameKey: 'mcpPanel.presets.items.systemMonitor.name',
    descriptionKey: 'mcpPanel.presets.items.systemMonitor.description',
    configJson: toPresetJson('system-monitor', {
      transport: 'stdio',
      command: 'npx',
      args: [
        '-y',
        '--silent',
        '--registry=https://registry.npmjs.org/',
        '@modelcontextprotocol/server-system-monitor',
        '--stdio',
      ],
    }),
  },
]
