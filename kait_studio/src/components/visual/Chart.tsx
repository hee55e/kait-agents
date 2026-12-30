import { useMemo } from 'react'
import {
  LineChart,
  Line,
  BarChart,
  Bar,
  PieChart,
  Pie,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  Cell
} from 'recharts'

/**
 * Chart Types
 */
type ChartType = 'line' | 'bar' | 'pie' | 'area'

interface ChartDataPoint {
  [key: string]: string | number
}

interface ChartData {
  chart_type?: ChartType
  data?: ChartDataPoint[]
  x_key?: string
  y_keys?: string[]
  colors?: string[]
  show_legend?: boolean
  show_grid?: boolean
  stacked?: boolean
}

interface ChartProps {
  data: ChartData | null
  title?: string
}

/**
 * UVIP Chart Component
 *
 * Structured Output의 chart 컴포넌트를 렌더링
 *
 * Expected data format:
 * {
 *   chart_type: "line" | "bar" | "pie" | "area",
 *   data: [
 *     { name: "Jan", value: 400, value2: 240 },
 *     { name: "Feb", value: 300, value2: 139 },
 *   ],
 *   // Optional:
 *   x_key: "name",       // X축 데이터 키 (기본: "name")
 *   y_keys: ["value"],   // Y축 데이터 키 배열 (기본: ["value"])
 *   colors: ["#8884d8"], // 시리즈별 색상
 *   show_legend: true,
 *   show_grid: true,
 *   stacked: false       // 누적 차트 여부
 * }
 */

// 기본 색상 팔레트
// 기본 색상 팔레트 (테마 반응형)
const DEFAULT_COLORS = [
  'var(--color-matrix-green)',
  'var(--color-royal-gold)',
  'var(--color-electric-cyan)',
  'var(--color-network-blue)',
  'var(--color-alert-amber)',
  'var(--color-purple)',
  'var(--color-pink)',
  'var(--color-teal)'
]

export default function Chart({ data, title }: ChartProps) {
  const {
    chart_type = 'line',
    data: chartData = [],
    x_key = 'name',
    y_keys = ['value'],
    colors = DEFAULT_COLORS,
    show_legend = true,
    show_grid = true,
    stacked = false
  } = data || {}

  // 데이터 유효성 검사
  const validData = useMemo(() => {
    if (!Array.isArray(chartData) || chartData.length === 0) {
      return []
    }
    return chartData
  }, [chartData])

  if (validData.length === 0) {
    return (
      <div className="p-4 text-ide-muted text-sm">
        No chart data available
      </div>
    )
  }

  const renderChart = () => {
    const commonProps = {
      data: validData,
      margin: { top: 5, right: 30, left: 20, bottom: 5 }
    }

    switch (chart_type) {
      case 'bar':
        return (
          <BarChart {...commonProps}>
            {show_grid && <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />}
            <XAxis dataKey={x_key} stroke="var(--text-muted)" fontSize={12} />
            <YAxis stroke="var(--text-muted)" fontSize={12} />
            <Tooltip
              contentStyle={{
                backgroundColor: 'var(--bg-tertiary)',
                border: '1px solid var(--border-default)',
                borderRadius: '4px'
              }}
            />
            {show_legend && <Legend />}
            {y_keys.map((key, idx) => (
              <Bar
                key={key}
                dataKey={key}
                fill={colors[idx % colors.length]}
                stackId={stacked ? 'stack' : undefined}
              />
            ))}
          </BarChart>
        )

      case 'pie':
        return (
          <PieChart>
            <Pie
              data={validData}
              dataKey={y_keys[0]}
              nameKey={x_key}
              cx="50%"
              cy="50%"
              outerRadius={80}
              label
            >
              {validData.map((_, idx) => (
                <Cell key={`cell-${idx}`} fill={colors[idx % colors.length]} />
              ))}
            </Pie>
            <Tooltip
              contentStyle={{
                backgroundColor: 'var(--bg-tertiary)',
                border: '1px solid var(--border-default)',
                borderRadius: '4px'
              }}
            />
            {show_legend && <Legend />}
          </PieChart>
        )

      case 'area':
        return (
          <AreaChart {...commonProps}>
            {show_grid && <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />}
            <XAxis dataKey={x_key} stroke="var(--text-muted)" fontSize={12} />
            <YAxis stroke="var(--text-muted)" fontSize={12} />
            <Tooltip
              contentStyle={{
                backgroundColor: 'var(--bg-tertiary)',
                border: '1px solid var(--border-default)',
                borderRadius: '4px'
              }}
            />
            {show_legend && <Legend />}
            {y_keys.map((key, idx) => (
              <Area
                key={key}
                type="monotone"
                dataKey={key}
                stroke={colors[idx % colors.length]}
                fill={colors[idx % colors.length]}
                fillOpacity={0.3}
                stackId={stacked ? 'stack' : undefined}
              />
            ))}
          </AreaChart>
        )

      case 'line':
      default:
        return (
          <LineChart {...commonProps}>
            {show_grid && <CartesianGrid strokeDasharray="3 3" stroke="var(--border-default)" />}
            <XAxis dataKey={x_key} stroke="var(--text-muted)" fontSize={12} />
            <YAxis stroke="var(--text-muted)" fontSize={12} />
            <Tooltip
              contentStyle={{
                backgroundColor: 'var(--bg-tertiary)',
                border: '1px solid var(--border-default)',
                borderRadius: '4px'
              }}
            />
            {show_legend && <Legend />}
            {y_keys.map((key, idx) => (
              <Line
                key={key}
                type="monotone"
                dataKey={key}
                stroke={colors[idx % colors.length]}
                strokeWidth={2}
                dot={{ fill: colors[idx % colors.length], strokeWidth: 2 }}
              />
            ))}
          </LineChart>
        )
    }
  }

  return (
    <div className="my-2 rounded-lg border border-ide-border overflow-hidden">
      {title && (
        <div className="px-4 py-2 bg-ide-sidebar border-b border-ide-border">
          <h4 className="text-sm font-medium text-ide-text">{title}</h4>
        </div>
      )}
      <div className="p-4 bg-ide-bg">
        <ResponsiveContainer width="100%" height={300}>
          {renderChart()}
        </ResponsiveContainer>
      </div>
    </div>
  )
}
