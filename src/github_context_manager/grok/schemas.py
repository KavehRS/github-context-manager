"""Strict JSON Schemas for xAI Responses API structured outputs (`text.format`)."""

from __future__ import annotations

from typing import Any

PROJECT_CLASSIFICATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "project_type": {
            "type": "string",
            "enum": [
                "web-application",
                "backend-service",
                "cli-tool",
                "library",
                "infrastructure",
                "data-pipeline",
                "monorepo",
                "documentation",
                "automation",
                "mobile-app",
                "unknown",
            ],
        },
        "primary_language": {"type": "string"},
        "languages": {"type": "array", "items": {"type": "string"}},
        "frameworks": {"type": "array", "items": {"type": "string"}},
        "architecture_style": {"type": "string"},
        "maturity": {
            "type": "string",
            "enum": [
                "prototype",
                "active",
                "production",
                "maintenance",
                "archived-candidate",
                "unknown",
            ],
        },
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "key_entrypoints": {"type": "array", "items": {"type": "string"}},
        "risk_flags": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": [
        "project_type",
        "primary_language",
        "languages",
        "frameworks",
        "architecture_style",
        "maturity",
        "confidence",
        "key_entrypoints",
        "risk_flags",
        "summary",
    ],
    "additionalProperties": False,
}

REPOSITORY_MEMORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overview": {"type": "string"},
        "architecture_summary": {"type": "string"},
        "key_modules": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "responsibility": {"type": "string"},
                },
                "required": ["path", "responsibility"],
                "additionalProperties": False,
            },
        },
        "conventions": {"type": "array", "items": {"type": "string"}},
        "dependencies_and_integrations": {"type": "array", "items": {"type": "string"}},
        "operational_notes": {"type": "array", "items": {"type": "string"}},
        "open_questions_and_gaps": {"type": "array", "items": {"type": "string"}},
        "change_summary": {"type": "string"},
    },
    "required": [
        "overview",
        "architecture_summary",
        "key_modules",
        "conventions",
        "dependencies_and_integrations",
        "operational_notes",
        "open_questions_and_gaps",
        "change_summary",
    ],
    "additionalProperties": False,
}

MASTER_PROMPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "role_definition": {"type": "string"},
        "repository_purpose": {"type": "string"},
        "tech_stack_and_constraints": {"type": "array", "items": {"type": "string"}},
        "coding_standards": {"type": "array", "items": {"type": "string"}},
        "testing_and_validation": {"type": "array", "items": {"type": "string"}},
        "protected_boundaries": {"type": "array", "items": {"type": "string"}},
        "workflow_instructions": {"type": "array", "items": {"type": "string"}},
        "non_goals_and_guardrails": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "role_definition",
        "repository_purpose",
        "tech_stack_and_constraints",
        "coding_standards",
        "testing_and_validation",
        "protected_boundaries",
        "workflow_instructions",
        "non_goals_and_guardrails",
    ],
    "additionalProperties": False,
}
