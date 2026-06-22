export interface BungieAuth {
  access_token: string;
  membership_type: number;
  membership_id: string;
  display_name?: string;
}

export interface ChatResponse {
  reply: string;
  tool_calls: string[];
}

export interface ChatMessage {
  id: string;
  role: "user" | "ghost";
  text: string;
  tools?: string[];
  error?: boolean;
  retry?: string;
}
