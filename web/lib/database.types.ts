
export type Json = string | number | boolean | null | { [key: string]: Json | undefined } | Json[]

export type Database = {

  "graphql_public": {
          Tables: {
            [_ in never]: never
          }
          Views: {
            [_ in never]: never
          }
          Functions: {
            "graphql":
{ Args: { "extensions"?: Json,"operationName"?: string,"query"?: string,"variables"?: Json }; Returns: Json
                           }
          }
          Enums: {
            [_ in never]: never
          }
          CompositeTypes: {
            [_ in never]: never
          }
        },"public": {
          Tables: {
            "answer_cache": {
                  Row: {
                    "answer": string,"citations": Json | null,"created_at": string,"id": string,"org_id": string,"question": string,"question_embedding": string | null,"team_id": string
                  }
                  ComputedFields: never
                  Insert: {
                    "answer": string,"citations"?: Json | null,"created_at"?: string,"id"?: string,"org_id": string,"question": string,"question_embedding"?: string | null,"team_id": string
                  }
                  Update: {
                    "answer"?: string,"citations"?: Json | null,"created_at"?: string,"id"?: string,"org_id"?: string,"question"?: string,"question_embedding"?: string | null,"team_id"?: string
                  }
                  Relationships: [
                    {
      foreignKeyName: "answer_cache_team_id_org_id_fkey"
      columns: ["team_id","org_id"]
isOneToOne: false
      referencedRelation: "teams"
      referencedColumns: ["id","org_id"]
    }
                  ]
                },"chunks": {
                  Row: {
                    "char_count": number | null,"chunk_index": number,"chunk_type": string,"content": string,"content_morphs": string | null,"created_at": string,"document_id": string,"embedding": string | null,"heading_path": (string)[],"id": string,"metadata": NonNullable<Json>,"org_id": string,"page_end": number | null,"page_start": number | null,"section_title": string | null,"team_id": string,"token_estimate": number | null,"tsv": unknown
                  }
                  ComputedFields: never
                  Insert: {
                    "char_count"?: number | null,"chunk_index": number,"chunk_type"?: string,"content": string,"content_morphs"?: string | null,"created_at"?: string,"document_id": string,"embedding"?: string | null,"heading_path"?: (string)[],"id"?: string,"metadata"?: NonNullable<Json>,"org_id": string,"page_end"?: number | null,"page_start"?: number | null,"section_title"?: string | null,"team_id": string,"token_estimate"?: number | null,"tsv"?: never
                  }
                  Update: {
                    "char_count"?: number | null,"chunk_index"?: number,"chunk_type"?: string,"content"?: string,"content_morphs"?: string | null,"created_at"?: string,"document_id"?: string,"embedding"?: string | null,"heading_path"?: (string)[],"id"?: string,"metadata"?: NonNullable<Json>,"org_id"?: string,"page_end"?: number | null,"page_start"?: number | null,"section_title"?: string | null,"team_id"?: string,"token_estimate"?: number | null,"tsv"?: never
                  }
                  Relationships: [
                    {
      foreignKeyName: "chunks_document_id_fkey"
      columns: ["document_id"]
isOneToOne: false
      referencedRelation: "documents"
      referencedColumns: ["id"]
    },{
      foreignKeyName: "chunks_team_id_org_id_fkey"
      columns: ["team_id","org_id"]
isOneToOne: false
      referencedRelation: "teams"
      referencedColumns: ["id","org_id"]
    }
                  ]
                },"conversations": {
                  Row: {
                    "created_at": string,"id": string,"org_id": string,"title": string | null,"updated_at": string,"user_id": string
                  }
                  ComputedFields: never
                  Insert: {
                    "created_at"?: string,"id"?: string,"org_id": string,"title"?: string | null,"updated_at"?: string,"user_id": string
                  }
                  Update: {
                    "created_at"?: string,"id"?: string,"org_id"?: string,"title"?: string | null,"updated_at"?: string,"user_id"?: string
                  }
                  Relationships: [
                    {
      foreignKeyName: "conversations_org_id_fkey"
      columns: ["org_id"]
isOneToOne: false
      referencedRelation: "organizations"
      referencedColumns: ["id"]
    },{
      foreignKeyName: "conversations_user_id_fkey"
      columns: ["user_id"]
isOneToOne: false
      referencedRelation: "profiles"
      referencedColumns: ["id"]
    }
                  ]
                },"documents": {
                  Row: {
                    "checksum": string | null,"chunk_count": number | null,"created_at": string,"embedded_chunks": number,"embedding_error": string | null,"embedding_status": string,"error_message": string | null,"file_path": string | null,"file_size": number | null,"file_type": string | null,"id": string,"mime_type": string | null,"org_id": string,"owner_id": string | null,"page_count": number | null,"parsed_path": string | null,"processing_stage": string | null,"status": string,"team_id": string,"title": string,"updated_at": string,"uploaded_by": string | null
                  }
                  ComputedFields: never
                  Insert: {
                    "checksum"?: string | null,"chunk_count"?: number | null,"created_at"?: string,"embedded_chunks"?: number,"embedding_error"?: string | null,"embedding_status"?: string,"error_message"?: string | null,"file_path"?: string | null,"file_size"?: number | null,"file_type"?: string | null,"id"?: string,"mime_type"?: string | null,"org_id": string,"owner_id"?: string | null,"page_count"?: number | null,"parsed_path"?: string | null,"processing_stage"?: string | null,"status"?: string,"team_id": string,"title": string,"updated_at"?: string,"uploaded_by"?: string | null
                  }
                  Update: {
                    "checksum"?: string | null,"chunk_count"?: number | null,"created_at"?: string,"embedded_chunks"?: number,"embedding_error"?: string | null,"embedding_status"?: string,"error_message"?: string | null,"file_path"?: string | null,"file_size"?: number | null,"file_type"?: string | null,"id"?: string,"mime_type"?: string | null,"org_id"?: string,"owner_id"?: string | null,"page_count"?: number | null,"parsed_path"?: string | null,"processing_stage"?: string | null,"status"?: string,"team_id"?: string,"title"?: string,"updated_at"?: string,"uploaded_by"?: string | null
                  }
                  Relationships: [
                    {
      foreignKeyName: "documents_org_id_fkey"
      columns: ["org_id"]
isOneToOne: false
      referencedRelation: "organizations"
      referencedColumns: ["id"]
    },{
      foreignKeyName: "documents_team_id_org_id_fkey"
      columns: ["team_id","org_id"]
isOneToOne: false
      referencedRelation: "teams"
      referencedColumns: ["id","org_id"]
    },{
      foreignKeyName: "documents_uploaded_by_fkey"
      columns: ["uploaded_by"]
isOneToOne: false
      referencedRelation: "profiles"
      referencedColumns: ["id"]
    }
                  ]
                },"messages": {
                  Row: {
                    "citations": Json | null,"content": string,"conversation_id": string,"cost_usd": number | null,"created_at": string,"feedback": number | null,"id": string,"latency_ms": number | null,"model": string | null,"role": string,"tokens_in": number | null,"tokens_out": number | null
                  }
                  ComputedFields: never
                  Insert: {
                    "citations"?: Json | null,"content": string,"conversation_id": string,"cost_usd"?: number | null,"created_at"?: string,"feedback"?: number | null,"id"?: string,"latency_ms"?: number | null,"model"?: string | null,"role": string,"tokens_in"?: number | null,"tokens_out"?: number | null
                  }
                  Update: {
                    "citations"?: Json | null,"content"?: string,"conversation_id"?: string,"cost_usd"?: number | null,"created_at"?: string,"feedback"?: number | null,"id"?: string,"latency_ms"?: number | null,"model"?: string | null,"role"?: string,"tokens_in"?: number | null,"tokens_out"?: number | null
                  }
                  Relationships: [
                    {
      foreignKeyName: "messages_conversation_id_fkey"
      columns: ["conversation_id"]
isOneToOne: false
      referencedRelation: "conversations"
      referencedColumns: ["id"]
    }
                  ]
                },"organizations": {
                  Row: {
                    "created_at": string,"id": string,"name": string
                  }
                  ComputedFields: never
                  Insert: {
                    "created_at"?: string,"id"?: string,"name": string
                  }
                  Update: {
                    "created_at"?: string,"id"?: string,"name"?: string
                  }
                  Relationships: [

                  ]
                },"profiles": {
                  Row: {
                    "answer_language": string,"can_hire": boolean,"created_at": string,"full_name": string | null,"id": string,"org_id": string,"role": string
                  }
                  ComputedFields: never
                  Insert: {
                    "answer_language"?: string,"can_hire"?: boolean,"created_at"?: string,"full_name"?: string | null,"id": string,"org_id": string,"role"?: string
                  }
                  Update: {
                    "answer_language"?: string,"can_hire"?: boolean,"created_at"?: string,"full_name"?: string | null,"id"?: string,"org_id"?: string,"role"?: string
                  }
                  Relationships: [
                    {
      foreignKeyName: "profiles_org_id_fkey"
      columns: ["org_id"]
isOneToOne: false
      referencedRelation: "organizations"
      referencedColumns: ["id"]
    }
                  ]
                },"team_members": {
                  Row: {
                    "team_id": string,"user_id": string
                  }
                  ComputedFields: never
                  Insert: {
                    "team_id": string,"user_id": string
                  }
                  Update: {
                    "team_id"?: string,"user_id"?: string
                  }
                  Relationships: [
                    {
      foreignKeyName: "team_members_team_id_fkey"
      columns: ["team_id"]
isOneToOne: false
      referencedRelation: "teams"
      referencedColumns: ["id"]
    },{
      foreignKeyName: "team_members_user_id_fkey"
      columns: ["user_id"]
isOneToOne: false
      referencedRelation: "profiles"
      referencedColumns: ["id"]
    }
                  ]
                },"teams": {
                  Row: {
                    "created_at": string,"id": string,"name": string,"org_id": string
                  }
                  ComputedFields: never
                  Insert: {
                    "created_at"?: string,"id"?: string,"name": string,"org_id": string
                  }
                  Update: {
                    "created_at"?: string,"id"?: string,"name"?: string,"org_id"?: string
                  }
                  Relationships: [
                    {
      foreignKeyName: "teams_org_id_fkey"
      columns: ["org_id"]
isOneToOne: false
      referencedRelation: "organizations"
      referencedColumns: ["id"]
    }
                  ]
                }
          }
          Views: {
            [_ in never]: never
          }
          Functions: {
            "can_access_document_path":
{ Args: { "object_name": string }; Returns: boolean
                           },
"current_org_id":
{ Args: Record<PropertyKey, never>; Returns: string
                           },
"current_team_ids":
{ Args: Record<PropertyKey, never>; Returns: string[]
                           },
"is_org_admin":
{ Args: Record<PropertyKey, never>; Returns: boolean
                           }
          }
          Enums: {
            [_ in never]: never
          }
          CompositeTypes: {
            [_ in never]: never
          }
        }
}

type DatabaseWithoutInternals = Omit<Database, '__InternalSupabase'>

type DefaultSchema = DatabaseWithoutInternals[Extract<keyof Database, "public">]

export type Tables<
  DefaultSchemaTableNameOrOptions extends
    | keyof (DefaultSchema["Tables"] & DefaultSchema["Views"])
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
        DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])
    : never = never
> = DefaultSchemaTableNameOrOptions extends { schema: keyof DatabaseWithoutInternals }
  ? (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
      DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])[TableName] extends {
      Row: infer R
    }
    ? R
    : never
  : DefaultSchemaTableNameOrOptions extends keyof (DefaultSchema["Tables"] & DefaultSchema["Views"])
  ? (DefaultSchema["Tables"] & DefaultSchema["Views"])[DefaultSchemaTableNameOrOptions] extends {
      Row: infer R
    }
    ? R
    : never
  : never

export type TablesInsert<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never = never
> = DefaultSchemaTableNameOrOptions extends { schema: keyof DatabaseWithoutInternals }
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Insert: infer I
    }
    ? I
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
  ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
      Insert: infer I
    }
    ? I
    : never
  : never

export type TablesUpdate<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never = never
> = DefaultSchemaTableNameOrOptions extends { schema: keyof DatabaseWithoutInternals }
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Update: infer U
    }
    ? U
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
  ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
      Update: infer U
    }
    ? U
    : never
  : never

export type Enums<
  DefaultSchemaEnumNameOrOptions extends
    | keyof DefaultSchema["Enums"]
    | { schema: keyof DatabaseWithoutInternals },
  EnumName extends DefaultSchemaEnumNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"]
    : never = never
> = DefaultSchemaEnumNameOrOptions extends { schema: keyof DatabaseWithoutInternals }
  ? DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"][EnumName]
  : DefaultSchemaEnumNameOrOptions extends keyof DefaultSchema["Enums"]
  ? DefaultSchema["Enums"][DefaultSchemaEnumNameOrOptions]
  : never

export type CompositeTypes<
  PublicCompositeTypeNameOrOptions extends
    | keyof DefaultSchema["CompositeTypes"]
    | { schema: keyof DatabaseWithoutInternals },
  CompositeTypeName extends PublicCompositeTypeNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"]
    : never = never
> = PublicCompositeTypeNameOrOptions extends { schema: keyof DatabaseWithoutInternals }
  ? DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"][CompositeTypeName]
  : PublicCompositeTypeNameOrOptions extends keyof DefaultSchema["CompositeTypes"]
  ? DefaultSchema["CompositeTypes"][PublicCompositeTypeNameOrOptions]
  : never

export const Constants = {
  "graphql_public": {
          Enums: {

          }
        },"public": {
          Enums: {

          }
        }
} as const
