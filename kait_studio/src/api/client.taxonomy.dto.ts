export interface TaxonomyTreeNodeDTO {
  path?: string
  name?: string
  count?: number
  children?: Record<string, TaxonomyTreeNodeDTO>
}

export interface TaxonomyTreeResponseDTO {
  tree: Record<string, TaxonomyTreeNodeDTO>
  categories: string[]
  uncategorized_count: number
  total_count: number
}

export interface TaxonomyEntitySearchItemDTO {
  id: string
  name: string
  description?: string | null
  category: string
  type: string
}

export interface TaxonomyEntitySearchResponseDTO {
  results: TaxonomyEntitySearchItemDTO[]
  count: number
}
