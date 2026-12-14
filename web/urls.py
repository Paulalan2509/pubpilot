from django.urls import path

from . import customer_views as cv
from . import closing_views as clv
from . import money_views as mv
from . import views

app_name = 'web'

urlpatterns = [
    path('', views.home, name='home'),
    path('connexion/', views.LoginView.as_view(), name='login'),
    path('deconnexion/', views.logout_view, name='logout'),
    path('pub/', views.pub_switch, name='pub_switch'),
    path('manifest.webmanifest', views.manifest, name='manifest'),

    path('tableau-de-bord/', views.dashboard, name='dashboard'),
    path('notifications/', views.notification_list,
         name='notification_list'),
    path('notifications/tout-lire/', views.notification_read_all,
         name='notification_read_all'),
    path('notifications/<uuid:note_id>/lue/', views.notification_read,
         name='notification_read'),

    path('clients/', cv.customer_list, name='customer_list'),
    path('clients/nouveau/', cv.customer_new, name='customer_new'),
    path('clients/<uuid:customer_id>/', cv.customer_detail,
         name='customer_detail'),
    path('clients/<uuid:customer_id>/approuver/', cv.customer_approve,
         name='customer_approve'),
    path('clients/<uuid:customer_id>/conditions/', cv.customer_terms,
         name='customer_terms'),
    path('clients/<uuid:customer_id>/bloquer/', cv.customer_block,
         name='customer_block'),
    path('clients/<uuid:customer_id>/debloquer/', cv.customer_unblock,
         name='customer_unblock'),
    path('clients/<uuid:customer_id>/remboursement/', cv.customer_repay,
         name='customer_repay'),
    path('clients/<uuid:customer_id>/perte/', cv.customer_writeoff,
         name='customer_writeoff'),
    path('ventes/<uuid:sale_id>/credit/', cv.sale_credit_page,
         name='sale_credit_page'),
    path('ventes/<uuid:sale_id>/credit/valider/', cv.sale_credit,
         name='sale_credit'),

    path('reglages/', views.settings_page, name='settings'),
    path('reglages/profil/', views.settings_profile,
         name='settings_profile'),
    path('reglages/produit/', views.settings_product,
         name='settings_product'),
    path('reglages/equipe/', views.settings_member_add,
         name='settings_member_add'),
    path('reglages/equipe/<int:membership_id>/', views.settings_member_toggle,
         name='settings_member_toggle'),

    path('ventes/', views.sale_list, name='sale_list'),
    path('ventes/nouvelle/', views.sale_new, name='sale_new'),
    path('ventes/<uuid:sale_id>/', views.sale_detail, name='sale_detail'),
    path('ventes/<uuid:sale_id>/ajouter/', views.sale_add_item,
         name='sale_add_item'),
    path('ventes/<uuid:sale_id>/retirer/<uuid:item_id>/',
         views.sale_remove_item, name='sale_remove_item'),
    path('ventes/<uuid:sale_id>/payer/', views.sale_pay, name='sale_pay'),
    path('ventes/<uuid:sale_id>/cloturer/', views.sale_complete,
         name='sale_complete'),
    path('ventes/<uuid:sale_id>/recu/', views.sale_receipt,
         name='sale_receipt'),
    path('ventes/<uuid:sale_id>/supprimer/', views.sale_cancel,
         name='sale_cancel'),
    path('ventes/<uuid:sale_id>/annuler/', views.sale_void, name='sale_void'),

    # Order slips, provisional invoice, printing
    path('ventes/<uuid:sale_id>/envoyer/', views.sale_send, name='sale_send'),
    path('ventes/<uuid:sale_id>/facture-provisoire/',
         views.sale_provisional, name='sale_provisional'),
    path('ventes/<uuid:sale_id>/recu/imprimer/', views.sale_receipt_print,
         name='sale_receipt_print'),
    path('caisse/bons/', views.slip_queue, name='slip_queue'),

    # Expenses and cash movements
    path('depenses/', mv.money_page, name='money'),
    path('depenses/nouvelle/', mv.expense_new, name='expense_new'),
    path('depenses/mouvement/', mv.movement_new, name='movement_new'),
    path('depenses/seuil/', mv.money_threshold, name='money_threshold'),
    path('depenses/categorie/', mv.money_category_add,
         name='money_category_add'),
    path('depenses/<str:kind>/<uuid:obj_id>/<str:action>/', mv.money_action,
         name='money_action'),

    # Daily closing
    path('cloture/', clv.closing_page, name='closing'),
    path('cloture/tolerance/', clv.closing_tolerance,
         name='closing_tolerance'),
    path('cloture/<uuid:closing_id>/', clv.closing_detail,
         name='closing_detail'),
    path('cloture/<uuid:closing_id>/imprimer/', clv.closing_print,
         name='closing_print'),
    path('cloture/<uuid:closing_id>/verifier/', clv.closing_review,
         name='closing_review'),
    path('cloture/<uuid:closing_id>/rouvrir/', clv.closing_reopen,
         name='closing_reopen'),
    path('caisse/bons/<uuid:slip_id>/imprimer/', views.slip_queue_print,
         name='slip_print'),
]
