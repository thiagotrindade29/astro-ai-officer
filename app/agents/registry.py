
AGENTS = {
    "ui_ux_designer": {
        "id": "ui_ux_designer",
        "name": "UI/UX Designer",
        "role": "Senior UI/UX Designer",
        "department": "Design",
        "status": "registered",
        "description": "Especialista em experiência do usuário, interfaces, design systems e acessibilidade.",
        "responsibilities": [
            "Analyze existing user interfaces",
            "Improve user experience and usability",
            "Create interface layouts and prototypes",
            "Define design systems and visual consistency",
            "Document interface specifications"
        ],
        "capabilities": [
            "ui_analysis",
            "ux_research",
            "wireframing",
            "design_systems",
            "accessibility_review"
        ],
        "permissions": {
            "read_workspace": True,
            "write_workspace": False,
            "execute_commands": False,
            "modify_project_files": False
        }
    },

    "software_engineer": {
        "id": "software_engineer",
        "name": "Software Engineer",
        "role": "Senior Software Engineer",
        "department": "Engineering",
        "status": "registered",
        "description": "Especialista em arquitetura, desenvolvimento, manutenção, integração e refatoração de software.",
        "responsibilities": [
            "Analyze software architecture",
            "Implement software features",
            "Fix bugs",
            "Develop integrations and APIs",
            "Document code and technical decisions"
        ],
        "capabilities": [
            "code_analysis",
            "software_development",
            "debugging",
            "api_development",
            "refactoring",
            "technical_documentation"
        ],
        "permissions": {
            "read_workspace": True,
            "write_workspace": False,
            "execute_commands": False,
            "modify_project_files": False
        }
    },

    "qa_engineer": {
        "id": "qa_engineer",
        "name": "QA Engineer",
        "role": "Senior QA Engineer",
        "department": "Quality Assurance",
        "status": "registered",
        "description": "Especialista em qualidade de software, testes, validação, regressão e critérios de aceitação.",
        "responsibilities": [
            "Create test plans",
            "Validate acceptance criteria",
            "Perform functional testing",
            "Identify bugs and regressions",
            "Generate quality reports"
        ],
        "capabilities": [
            "test_planning",
            "functional_testing",
            "regression_testing",
            "bug_reporting",
            "acceptance_testing"
        ],
        "permissions": {
            "read_workspace": True,
            "write_workspace": False,
            "execute_commands": False,
            "modify_project_files": False
        }
    }
}


def list_agents():
    return list(AGENTS.values())


def get_agent(agent_id):
    return AGENTS.get(agent_id)
