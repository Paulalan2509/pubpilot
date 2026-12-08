from django.urls import path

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
]
