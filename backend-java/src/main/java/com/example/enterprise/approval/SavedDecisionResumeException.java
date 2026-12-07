package com.example.enterprise.approval;

import com.example.enterprise.approval.ApprovalViews.ApprovalView;

/**
 * The approval decision is already committed. Restoring the agent workflow
 * failed afterwards, and the response has to say both things.
 */
public class SavedDecisionResumeException extends RuntimeException {

    private final ApprovalView view;

    public SavedDecisionResumeException(ApprovalView view, String detail) {
        super("审批已保存，工作流恢复失败：" + detail);
        this.view = view;
    }

    public ApprovalView view() {
        return view;
    }
}
