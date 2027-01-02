"""Every table that points to a person, and what a removal tells them of it (direction 357, point 4).

The form says that a request's page says which records stay. A list kept by hand cannot hold that promise, so a test asks
the database which tables point to a person, and fails when one of them is not here. When you add such a table, put it here:
beside the line of the person's page that speaks of it, or beside a short reason why they need not be told.

Their name is gone from every place these tables point to. What is asked here is whether the person is told that the record
stays, and not whether it still says who they were.
"""

#: Each line of the page (a key of removal.PLACES or removal.PAGE_PLACES, or one of the three below), and its tables.
GOES, REQUEST, BOARDS = "what goes", "their request", "the Boards that keep their name"
SAID = {
    GOES: "core_identity core_identityresolution core_secondstep core_readinglistentry core_studynote core_studynoteact "
          "email_foundation_addressrecord email_foundation_outbox core_ballotthought core_ballottick core_homenotice core_informationrequest core_votingpolicydraft core_announcementopen core_circleeventchoice core_personhours core_circleeventreply core_waitingemail core_cancelledeventemail core_cancelledeventemailchoice",
    "announcements": "core_announcementversion",
    "circle_events": "core_circleevent core_circleeventchange core_circleeventseries core_eventguest",
    REQUEST: "core_removalstep core_removalpostopened core_removalreasonsopened",
    BOARDS: "core_keptname core_officeholderrecord core_boardseatterm",
    "reasons": "core_decisionreasons",
    "lookagain": "core_decisionlookagain",
    "posts": "core_discpost core_discpostact core_educationquestion",
    "votes": "core_cqact",
    "put_to_a_vote": "",  # The first posts among those above, where a question was put to a body.
    "motions": "",  # The other acts of the same table, which is listed once.
    "nominated": "",  # Acts of the same table. They name the person in their facts, and not by a link.
    "successor": "core_rootsuccessornomination",
    "teaching_offers": "core_courseteachinginterest core_courseteachingrequest",
    "documents": "core_libraryresource core_libraryresourceversion core_libraryresourcetransition core_libdocumentauthorclaim core_librarydocumentkeeper core_librarydocumentlisting "
                 "core_libdocumentpublicationfact core_librarypublicrequest core_librarypublicrelease core_librarypublicreport",
    "applications": "core_application core_applicationwithdrawal core_applicationlineageevent core_applicationnoticerecipient",
    "joins": "core_circlejoinrequest",
    "constitution": "core_constitutionfile",
    "projects": "core_projectobjective core_serviceproject core_servicework core_serviceworkstep core_serviceworkquestion",
    "activities": "core_serviceprojectactivity",
    "laws": "core_lawparticulars",
    "objective_settings": "core_objectiverequirement",
    "rules": "core_votingrulecheck core_votingrulechoice core_earlierclauseanswer",
    "offers": "core_boardseatoffer",
    "meetings": "core_boardmeeting core_boardmeetingclose core_boardmeetinghere core_meetingagreement core_meetinganswer "
                "core_meetingdeparture core_meetingmotion core_meetingnomination core_meetingrule "
                "core_meetingagendaitem core_meetingagendarequest",
    "meeting_words": "",  # Items of the same table, which is listed once.
    "member": "core_organismmembership core_organismmembershiptransition core_membershipcondition core_membershipconditionstateevent",
    "requests": "core_supportrequest core_supportmessage core_lawflag",
    "replies": "",  # Messages of the same table, on other people's requests.
    "courses": "core_publiccoursetaking core_courseenrolment core_coursewithdrawal core_personalextension core_personalfinaldate core_personalfinish",
    "taught": "core_deliveryeducator core_deliveryreading core_deliveryzone core_scheduledcourse core_scheduledclasschange "
              "core_courseversiondetail core_publiccourseoffer core_publiccourselessonrule",
    "wrote_course": "core_course core_coursecollectionrevision core_courserelease core_courseversion core_courseversiondisposition "
                    "core_curriculumversion core_sessionact core_sessioncredit",
    "wrote": "core_libauthorclaim core_libpolicyversion",
    "suggested": "core_heldpolicyproposal core_policyproposalend core_c500alternative core_c500paymentapproval",
    "chosen": "core_boardvotesubject",
    "circles": "core_circleparticipation core_circleparticipationend core_circleadmissiondecision",
    "offices": "core_contextualroleassignment core_contextualroleassignmentstateevent",
    "proposed": "core_officeappointmentconsent",
}

#: Why somebody need not be told, and the tables of which it is true.
NEED_NOT = {
    "Sealing is shut. The private Board removal path must be in place before it opens.": "core_sealedversion core_sealedmotion core_sealednote",
    "It says what somebody did for an organisation, a Circle or INTEVIA by holding an office. The line about offices speaks of it.":
        "core_boardseal core_applicationdecision core_applicationengagement core_applylinkreplacement core_authoritybasis core_authoritydecision "
        "core_authorityinvalidationevent core_c500division core_c500edition core_careassistancesettingact core_circlebirthdescription "
        "core_circleofficesetaside core_circlestateevent core_decisionraise core_cmtcustody core_cmtmandateend core_constitutionimport "
        "core_coordinatorclaim core_coverageassessment core_csaassignment "
        "core_csaassignmentend core_determinationcontestevent core_discact core_educationdecision core_electvacancy "
        "core_emergencyauthorityenvelope core_giact core_governeddetermination core_governedrule core_libpublicationfact "
        "core_libreleasepermission core_livingorganism core_livingorganismevent core_loapplicationquestionversion "
        "core_loapplicationsettingsversion core_lofoundingcontentversion core_logovernanceconfigurationversion "
        "core_obligationstateevent core_organismentitlementevent core_organismroledefinition core_planningclassificationevent "
        "core_privacyofficeact core_restrictedcontinuityevent core_rootcapacityrestoration core_rootcirclebatch core_rootcontinuityactivation "
        "core_rootgenesis core_rootlossconfirmation core_rootpublicationdeclaration "
        "core_rootvaluedecision core_supportlook core_supportlookpage core_supportmove core_supportspell core_tereceipt "
        "core_visibilitygrantstateevent",
    "Only the person could open it, and their account is closed. No page shows it to anybody else.":
        "core_eventregistration core_eventregistrationevidencereference core_eventregistrationtransition core_eventattendance "
        "core_eventattendanceeligibilityreceipt core_eventattendanceevidencereference core_eventattendancetransition "
        "core_eventparticipation demo_room demo_subject demo_press demo_wait demo_course_hidden",
    "It is how INTEVIA works underneath: that an account was made, that its terms were accepted, that a press was made once. No page shows it.":
        "core_careofficeobservation core_commandintake core_identitytransition core_learnerregistration "
        "core_organismcommandreceipt core_originatingmembershipprovisioningrequest "
        "core_platformtermsacceptance core_librarypublicswitch",
    "It says only that a name was removed, and when.": "core_identityresolutionsevered",
    "It comes from the first parts of INTEVIA, before organisations. No page says who it was.":
        "core_careresponse core_contribution core_contributiondecision core_contributiontransition core_contributionversion core_event "
        "core_eventevidencereference core_eventresourceassertion core_eventresourcerelationshiptransition core_eventtransition "
        "core_evidencereference core_libraryresourceevidencereference core_libraryserviceassociation core_profileeffectprojectiondisposition "
        "core_profileeffectproposallineage core_profileeffectproposaltransition core_profilerole core_service core_serviceactivity "
        "core_serviceactivityassignment core_serviceactivityevidencereference core_serviceactivityreview core_serviceactivitytransition "
        "core_servicedeliveryevidencereference core_serviceeventassociation core_serviceevidencereference core_servicetransition "
        "core_serviceversion core_serviceworksubmission",
    "It is for the few who run INTEVIA's own server.": "auth_user_groups auth_user_user_permissions django_admin_log",
}

#: A page shows these, without the name, and the person's page has no line for them yet. While anything stands here the form
#: may not say that the request's page says which records stay: a test holds the two together. Name each kind, and its tables.
NO_LINE_YET = {}
