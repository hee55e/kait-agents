declare module 'd3-force' {
  export interface ForceManyBody<NodeDatum> {
    strength(strength?: number): this
    distanceMin(distance?: number): this
    distanceMax(distance?: number): this
    theta(theta?: number): this
  }

  export interface ForceLink<NodeDatum, LinkDatum> {
    distance(distance?: number): this
    strength(strength?: number): this
  }

  export interface ForceCollide<NodeDatum> {
    radius(radius?: number): this
    strength(strength?: number): this
    iterations(iterations?: number): this
  }

  export interface ForceRadial<NodeDatum> {
    strength(strength?: number): this
  }

  export function forceRadial<NodeDatum>(radius?: number, x?: number, y?: number): ForceRadial<NodeDatum>
  export function forceCollide<NodeDatum>(radius?: number): ForceCollide<NodeDatum>
}
